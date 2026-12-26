use serde_json::Value;
use std::{
    ffi::OsString,
    fs::File,
    io::{self, Read, Write},
    os::{fd::AsRawFd, unix::process::CommandExt},
    path::Path,
    process::{Child, Command, ExitStatus, Stdio},
    sync::mpsc::{self, Receiver},
    time::{Duration, Instant},
};

pub struct QemuChild(Child, Option<Receiver<bool>>);

impl QemuChild {
    pub fn spawn(executable: &Path, argv: &[String]) -> io::Result<Self> {
        let mut command = Self::command(executable, argv)?;
        command.spawn().map(|child| Self(child, None))
    }

    /// Starts QEMU in its cgroup with every thread on `cpus` (empty keeps the parent's mask);
    /// vCPU and I/O threads are re-pinned later from QMP.
    pub(crate) fn spawn_pinned(
        executable: &Path,
        argv: &[String],
        env: impl IntoIterator<Item = (&'static str, OsString)>,
        cgroup_procs: Option<&File>,
        cpus: &[i64],
    ) -> io::Result<Self> {
        let mut command = Self::command(executable, argv)?;
        command.envs(env).stderr(Stdio::piped());
        if let Some(procs) = cgroup_procs {
            let fd = procs.as_raw_fd();
            // The child joins before QEMU can create any threads or submit I/O.
            // The parent holds the file through spawn and the fd closes on exec.
            unsafe {
                command.pre_exec(move || {
                    if libc::write(fd, b"0".as_ptr().cast(), 1) == 1 {
                        Ok(())
                    } else {
                        Err(io::Error::last_os_error())
                    }
                });
            }
        }
        if !cpus.is_empty() {
            let mask = cpu_set(cpus)?;
            // Threads QEMU creates later (vhost, render, main loop) inherit this mask.
            unsafe {
                command.pre_exec(move || {
                    if libc::sched_setaffinity(0, std::mem::size_of_val(&mask), &mask) == 0 {
                        Ok(())
                    } else {
                        Err(io::Error::last_os_error())
                    }
                });
            }
        }
        let mut child = Self(command.spawn()?, None);
        let stderr = child.0.stderr.take().expect("piped QEMU stderr");
        let (sender, receiver) = mpsc::channel();
        if let Err(error) = std::thread::Builder::new()
            .name("door-qemu-stderr".into())
            .spawn(move || relay_stderr(stderr, io::stderr(), sender))
        {
            // The caller has no Guest guard yet. Do not leave a QEMU process
            // holding its RAM and devices when creating the stderr worker fails.
            return match child.kill_and_reap() {
                Ok(_) => Err(error),
                Err(reap) => Err(io::Error::other(format!(
                    "start QEMU stderr worker: {error}; reap QEMU: {reap}"
                ))),
            };
        }
        child.1 = Some(receiver);
        Ok(child)
    }

    fn command(executable: &Path, argv: &[String]) -> io::Result<Command> {
        let args = argv.get(1..).ok_or_else(|| io::Error::other("empty QEMU argv"))?;
        let mut command = Command::new(executable);
        command.args(args);
        // A door can have tens of GiB mapped. The image's systemd-coredump
        // reads this limit from core_pattern's %c before opening any output file.
        unsafe {
            command.pre_exec(|| {
                let limit = libc::rlimit {
                    rlim_cur: 0,
                    rlim_max: 0,
                };
                if libc::setrlimit(libc::RLIMIT_CORE, &limit) == 0 {
                    Ok(())
                } else {
                    Err(io::Error::last_os_error())
                }
            });
        }
        Ok(command)
    }

    /// Call after reaping. Bound the wait in case a descendant inherited the pipe.
    pub(crate) fn vfio_mapping_failed(&mut self) -> bool {
        self.1
            .take()
            .and_then(|result| result.recv_timeout(Duration::from_millis(250)).ok())
            .unwrap_or(false)
    }

    pub fn id(&self) -> u32 {
        self.0.id()
    }

    pub fn poll_exit(&mut self) -> io::Result<Option<ExitStatus>> {
        self.0.try_wait()
    }

    pub fn kill_and_reap(&mut self) -> io::Result<ExitStatus> {
        self.kill_until(Instant::now() + Duration::from_secs(2))
    }

    pub(crate) fn kill_until(&mut self, deadline: Instant) -> io::Result<ExitStatus> {
        if let Some(status) = self.poll_exit()? {
            return Ok(status);
        }
        self.0.kill()?;
        loop {
            if let Some(status) = self.poll_exit()? {
                return Ok(status);
            }
            if Instant::now() >= deadline {
                return Err(io::Error::new(io::ErrorKind::TimedOut, "reaping QEMU"));
            }
            std::thread::sleep(Duration::from_millis(2));
        }
    }
}

const VFIO_MAPPING_ERROR: &[u8] = b"hardware error: vfio: DMA mapping failed, unable to continue";

fn relay_stderr(mut stderr: impl Read, mut journal: impl Write, result: mpsc::Sender<bool>) {
    let mut buffer = [0; 8192];
    let mut overlap = 0;
    let mut reported = false;
    loop {
        let n = match stderr.read(&mut buffer[overlap..]) {
            Ok(0) => break,
            Ok(n) => n,
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) => {
                eprintln!("Read door QEMU stderr: {error}");
                break;
            }
        };
        let end = overlap + n;
        if !reported
            && buffer[..end]
                .windows(VFIO_MAPPING_ERROR.len())
                .any(|part| part == VFIO_MAPPING_ERROR)
        {
            let _ = result.send(true);
            reported = true;
        }
        // Forward QEMU's original diagnostics to corridord's journal stream.
        let _ = journal.write_all(&buffer[overlap..end]);
        overlap = if reported {
            0
        } else {
            end.min(VFIO_MAPPING_ERROR.len() - 1)
        };
        buffer.copy_within(end - overlap..end, 0);
    }
    if !reported {
        let _ = result.send(false);
    }
}

impl Drop for QemuChild {
    fn drop(&mut self) {
        let _ = self.kill_and_reap();
    }
}

pub fn pin_threads(
    reply: &Value,
    pins: &[i64],
    affinity: &mut impl FnMut(i32, &[i64]) -> io::Result<()>,
) -> io::Result<()> {
    let bad_reply = || io::Error::other("unexpected query-cpus-fast topology");
    let cpus = reply.as_array().ok_or_else(bad_reply)?;
    let mut seen = vec![false; pins.len()];
    let mut tids = std::collections::BTreeSet::new();
    if cpus.len() != pins.len() {
        return Err(bad_reply());
    }
    for cpu in cpus {
        let index = cpu["cpu-index"]
            .as_u64()
            .and_then(|n| usize::try_from(n).ok())
            .ok_or_else(bad_reply)?;
        let tid = thread_id(cpu)?;
        if index >= pins.len() || seen[index] || !tids.insert(tid) {
            return Err(bad_reply());
        }
        seen[index] = true;
        affinity(tid, &pins[index..=index])?;
    }
    Ok(())
}

pub(crate) fn thread_id(thread: &Value) -> io::Result<i32> {
    thread["thread-id"]
        .as_i64()
        .and_then(|n| i32::try_from(n).ok())
        .filter(|&n| n > 0)
        .ok_or_else(|| io::Error::other("invalid QEMU thread ID"))
}

fn cpu_set(cpus: &[i64]) -> io::Result<libc::cpu_set_t> {
    let mut set = unsafe { std::mem::zeroed::<libc::cpu_set_t>() };
    for &cpu in cpus {
        if !(0..i64::from(libc::CPU_SETSIZE)).contains(&cpu) {
            return Err(io::Error::other("CPU outside affinity mask"));
        }
        unsafe { libc::CPU_SET(cpu as usize, &mut set) };
    }
    Ok(set)
}

pub fn set_affinity(tid: i32, cpus: &[i64]) -> io::Result<()> {
    let expected = cpu_set(cpus)?;
    let mut actual = expected;
    let size = std::mem::size_of_val(&expected);
    // Both masks are initialized objects of the size passed to the kernel.
    if unsafe { libc::sched_setaffinity(tid, size, &expected) } == -1
        || unsafe { libc::sched_getaffinity(tid, size, &mut actual) } == -1
    {
        return Err(io::Error::last_os_error());
    }
    if !unsafe { libc::CPU_EQUAL(&expected, &actual) } {
        return Err(io::Error::other("affinity readback differed"));
    }
    Ok(())
}

#[cfg(test)]
mod tests;
