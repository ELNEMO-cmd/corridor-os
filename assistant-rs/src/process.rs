use crate::{Result, fail};
use std::{
    collections::VecDeque,
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    os::{
        fd::{AsRawFd, FromRawFd},
        unix::{
            fs::{MetadataExt, OpenOptionsExt},
            process::CommandExt,
        },
    },
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::atomic::{AtomicBool, AtomicI32, Ordering},
    time::{Duration, Instant},
};
static GROUP: AtomicI32 = AtomicI32::new(0);
pub static CHECK_STOP: AtomicBool = AtomicBool::new(false);
extern "C" fn terminate(_: i32) {
    unsafe {
        let p = GROUP.load(Ordering::Relaxed);
        if p > 0 {
            libc::kill(-p, libc::SIGKILL);
        }
        if libc::getpgrp() == libc::getpid() {
            libc::kill(-libc::getpid(), libc::SIGKILL);
        }
        libc::_exit(143)
    }
}
pub fn lifecycle() {
    unsafe {
        if libc::getpgrp() != libc::getpid() {
            libc::setsid();
        }
        let parent = libc::getppid();
        libc::signal(libc::SIGTERM, terminate as *const () as usize);
        libc::signal(libc::SIGINT, terminate as *const () as usize);
        if libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGTERM) != 0
            || libc::getppid() != parent
            || parent == 1
        {
            terminate(0)
        }
    }
}
pub fn runtime() -> Result<PathBuf> {
    let base = std::env::var_os("XDG_RUNTIME_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(".local/run")
        });
    let root = base.join("corridor-freefall");
    if !root.exists() {
        use std::os::unix::fs::DirBuilderExt;
        std::fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(&root)?;
    }
    let m = fs::symlink_metadata(&root)?;
    if !m.is_dir() || m.uid() != unsafe { libc::getuid() } || m.mode() & 0o777 != 0o700 {
        return fail("Çalışma dizini kullanıcıya özel (0700) olmalı.");
    }
    Ok(root)
}
pub fn check(deadline: Instant) -> Result<()> {
    if Instant::now() >= deadline {
        return fail("Süre sınırına ulaşıldı.");
    }
    if CHECK_STOP.load(Ordering::Relaxed) && runtime()?.join("stop").exists() {
        return fail("Durduruldu.");
    }
    Ok(())
}
pub fn stop() -> Result<()> {
    OpenOptions::new()
        .write(true)
        .create(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW)
        .open(runtime()?.join("stop"))?;
    Ok(())
}
pub fn lock() -> Result<File> {
    let f = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW)
        .open(runtime()?.join("lock"))?;
    if unsafe { libc::flock(f.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
        return fail("Asistan başka bir görevle meşgul.");
    }
    let _ = fs::remove_file(runtime()?.join("stop"));
    CHECK_STOP.store(true, Ordering::Relaxed);
    Ok(f)
}
pub fn secret(path: &str) -> Result<String> {
    let mut f = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    let m = f.metadata()?;
    if !m.is_file() || m.uid() != unsafe { libc::getuid() } || m.mode() & 0o777 != 0o600 {
        return fail("Anahtar dosyası kullanıcıya ait ve 0600 olmalı.");
    }
    let mut b = Vec::new();
    std::io::Read::by_ref(&mut f)
        .take(258)
        .read_to_end(&mut b)?;
    if b.last() == Some(&b'\n') {
        b.pop();
    }
    if !(32..=256).contains(&b.len()) || !b.iter().all(|c| (33..=126).contains(c)) {
        return fail("Anahtar dosyası geçersiz.");
    }
    Ok(String::from_utf8(b)?)
}
pub fn readable(fd: i32, deadline: Instant) -> Result<bool> {
    check(deadline)?;
    let mut p = libc::pollfd {
        fd,
        events: libc::POLLIN,
        revents: 0,
    };
    let n = unsafe { libc::poll(&mut p, 1, 50) };
    if n < 0 && std::io::Error::last_os_error().kind() != std::io::ErrorKind::Interrupted {
        return Err(std::io::Error::last_os_error().into());
    }
    Ok(n > 0)
}
pub struct Lines {
    pub fd: i32,
    pending: Vec<u8>,
    pub max: usize,
}
impl Lines {
    pub fn new(fd: i32, max: usize) -> Self {
        Self {
            fd,
            pending: Vec::new(),
            max,
        }
    }
    pub fn next(&mut self, deadline: Instant) -> Result<String> {
        loop {
            check(deadline)?;
            if let Some(n) = self.pending.iter().position(|b| *b == b'\n') {
                if n > self.max {
                    return fail("Satır sınırı aşıldı.");
                }
                let raw = self.pending.drain(..=n).collect::<Vec<_>>();
                return Ok(String::from_utf8(raw[..raw.len() - 1].to_vec())?);
            }
            if self.pending.len() > self.max {
                return fail("Satır sınırı aşıldı.");
            }
            if !readable(self.fd, deadline)? {
                continue;
            }
            let mut b = [0u8; 4096];
            let n = unsafe { libc::read(self.fd, b.as_mut_ptr().cast(), b.len()) };
            if n <= 0 {
                return fail("Bağlantı kapandı.");
            }
            self.pending.extend_from_slice(&b[..n as usize]);
        }
    }
}
pub struct Guard {
    pub child: Child,
}
impl Guard {
    pub fn spawn(cmd: &mut Command) -> Result<Self> {
        cmd.process_group(0);
        unsafe {
            cmd.pre_exec(|| {
                let p = libc::getppid();
                if libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL) != 0 || libc::getppid() != p {
                    return Err(std::io::Error::last_os_error());
                }
                Ok(())
            });
        }
        let child = cmd.spawn()?;
        GROUP.store(child.id() as i32, Ordering::SeqCst);
        Ok(Self { child })
    }
}
impl Drop for Guard {
    fn drop(&mut self) {
        unsafe {
            libc::kill(-(self.child.id() as i32), libc::SIGKILL);
        }
        let _ = self.child.wait();
        GROUP.store(0, Ordering::SeqCst);
    }
}
pub struct Output {
    pub code: i32,
    pub bytes: Vec<u8>,
    pub truncated: bool,
}
pub fn run(
    cmd: &mut Command,
    input: Option<&[u8]>,
    deadline: Instant,
    limit: usize,
    truncate: bool,
    merge: bool,
) -> Result<Output> {
    check(deadline)?;
    let mut fds = [0; 2];
    if unsafe { libc::pipe2(fds.as_mut_ptr(), libc::O_CLOEXEC) } != 0 {
        return Err(std::io::Error::last_os_error().into());
    }
    let mut read = unsafe { File::from_raw_fd(fds[0]) };
    let write = unsafe { File::from_raw_fd(fds[1]) };
    cmd.stdout(write.try_clone()?);
    if merge {
        cmd.stderr(write);
    } else {
        cmd.stderr(Stdio::null());
        drop(write);
    }
    cmd.stdin(if input.is_some() {
        Stdio::piped()
    } else {
        Stdio::null()
    });
    let mut guard = Guard::spawn(cmd)?;
    cmd.stdout(Stdio::null()).stderr(Stdio::null());
    // Feed stdin from a helper thread: a child that stops reading (or fills its stdout
    // first) must not block us past the deadline/stop checks below. When the deadline
    // fires, Guard::drop kills the process group, the pipe closes and the writer ends
    // with EPIPE (Rust ignores SIGPIPE). The error is irrelevant: the exit status and
    // output decide the result.
    let writer = match input {
        Some(data) => {
            let mut stdin = guard.child.stdin.take().ok_or("stdin yok")?;
            let data = data.to_vec();
            Some(std::thread::spawn(move || {
                let _ = stdin.write_all(&data);
            }))
        }
        None => None,
    };
    unsafe {
        libc::fcntl(read.as_raw_fd(), libc::F_SETFL, libc::O_NONBLOCK);
    }
    let mut head = Vec::new();
    let mut tail = VecDeque::new();
    let mut truncated = false;
    loop {
        check(deadline)?;
        if !readable(read.as_raw_fd(), deadline)? {
            continue;
        }
        let mut buf = [0; 8192];
        match read.read(&mut buf) {
            Ok(0) => break,
            Ok(n) => {
                for b in &buf[..n] {
                    if head.len() < if truncate { limit / 2 } else { limit } {
                        head.push(*b);
                    } else if truncate {
                        tail.push_back(*b);
                        if tail.len() > limit / 2 {
                            tail.pop_front();
                            truncated = true;
                        }
                    } else {
                        return fail("Çıktı sınırı aşıldı.");
                    }
                }
            }
            Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => (),
            Err(e) => return Err(e.into()),
        }
    }
    let status = loop {
        check(deadline)?;
        if let Some(s) = guard.child.try_wait()? {
            break s;
        }
        std::thread::sleep(Duration::from_millis(5));
    };
    // Never join the writer: a surviving grandchild could still hold stdin. Dropping the
    // handle detaches it; Guard::drop (below) kills the group and unblocks it.
    drop(writer);
    if truncated {
        head.extend_from_slice(b"\n[... output truncated ...]\n");
    }
    head.extend(tail);
    Ok(Output {
        code: status.code().unwrap_or(-1),
        bytes: head,
        truncated,
    })
}
pub fn capture(args: &[&str], seconds: u64, limit: usize) -> Result<Vec<u8>> {
    let (program, rest) = args.split_first().ok_or("Komut boş.")?;
    let mut cmd = Command::new(program);
    cmd.args(rest);
    let out = run(
        &mut cmd,
        None,
        Instant::now() + Duration::from_secs(seconds),
        limit,
        false,
        false,
    )?;
    if out.code != 0 {
        return fail(&format!("{} başarısız ({}).", args[0], out.code));
    }
    Ok(out.bytes)
}
