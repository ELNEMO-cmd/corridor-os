use std::{
    error::Error,
    fs::{self, File},
    io::{self, Read},
    path::Path,
    time::{Duration, Instant},
};

use rustix::event::{PollFd, PollFlags, Timespec, poll};
use smithay_client_toolkit::{
    compositor::{CompositorHandler, CompositorState, FrameCallbackData, Region},
    delegate_registry,
    output::{OutputHandler, OutputInfo, OutputState},
    reexports::client::{
        Connection, EventQueue, Proxy, QueueHandle,
        backend::WaylandError,
        delegate_noop,
        globals::registry_queue_init,
        protocol::{wl_output, wl_shm, wl_surface},
    },
    reexports::protocols::wp::viewporter::client::{wp_viewport, wp_viewporter},
    registry::{ProvidesRegistryState, RegistryState},
    registry_handlers,
    shell::{
        WaylandSurface,
        wlr_layer::{
            Anchor, KeyboardInteractivity, Layer, LayerShell, LayerShellHandler, LayerSurface,
            LayerSurfaceConfigure,
        },
    },
    shm::{
        Shm, ShmHandler,
        slot::{Buffer, SlotPool},
    },
};

use crate::{
    config::Config,
    effects::Kind,
    glass, live,
    render::Renderer,
    transition::{self, Direction},
    visibility::Visibility,
};

type Result<T> = std::result::Result<T, Box<dyn Error>>;
const POWER_CHECK_INTERVAL: Duration = Duration::from_secs(2);

pub fn run(config: Config) -> Result<()> {
    let mut visibility = Visibility::connect()?;
    let (mut queue, mut state) = connect(config, false)?;
    let mut clock = VisibleTime::default();
    let qh = queue.handle();
    loop {
        queue.dispatch_pending(&mut state)?;
        if let Some(error) = state.handler_error.take() {
            return Err(error);
        }
        visibility.update()?;
        let elapsed = clock.update(Instant::now(), visibility.home());
        let deadline = match elapsed {
            Some(elapsed) => state.draw_ready(&qh, elapsed)?,
            None => None,
        };
        wait(&queue, deadline, visibility.fd())?;
    }
}

fn connect(config: Config, overlay: bool) -> Result<(EventQueue<State>, State)> {
    let conn = Connection::connect_to_env()?;
    let (globals, queue) = registry_queue_init(&conn)?;
    let qh = queue.handle();
    let compositor = CompositorState::bind(&globals, &qh)?;
    if compositor.wl_compositor().version() < 4 {
        return Err("wl_compositor version 4 is required for buffer-coordinate damage".into());
    }
    let started = Instant::now();
    let state = State {
        overlay,
        viewporter: if overlay {
            None
        } else {
            globals.bind(&qh, 1..=1, ()).ok()
        },
        registry: RegistryState::new(&globals),
        outputs: OutputState::new(&globals, &qh),
        compositor,
        layer_shell: LayerShell::bind(&globals, &qh)?,
        shm: Shm::bind(&globals, &qh)?,
        wallpapers: Vec::new(),
        config,
        started,
        on_battery: false,
        battery_hold: None,
        next_power_check: started,
        handler_error: None,
    };
    Ok((queue, state))
}

pub struct Overlay {
    queue: EventQueue<State>,
    state: State,
    direction: Direction,
}

impl Overlay {
    pub fn new(config: Config, direction: Direction) -> Result<Self> {
        let (queue, state) = connect(config, true)?;
        Ok(Self {
            queue,
            state,
            direction,
        })
    }

    pub fn animate(&mut self, outgoing: bool) -> Result<()> {
        let qh = self.queue.handle();
        let duration = transition::phase(self.state.config.transition_duration, outgoing);
        let limit = Instant::now() + duration + Duration::from_millis(170);
        let mut start = None;
        let mut next = Instant::now();
        let mut endpoint_committed = false;
        loop {
            self.queue.dispatch_pending(&mut self.state)?;
            if let Some(error) = self.state.handler_error.take() {
                return Err(error);
            }
            let now = Instant::now();
            let surfaces = &mut self.state.wallpapers;
            if now >= limit {
                return Err("transition surface did not become ready".into());
            }
            let ready = !surfaces.is_empty()
                && surfaces.iter().all(|surface| {
                    surface.geometry().is_some()
                        && !surface.awaiting_frame
                        && surface
                            .transition_pixels
                            .as_ref()
                            .is_none_or(|(_, buffers, _)| {
                                buffers
                                    .iter()
                                    .any(|buffer| !buffer.slot().has_active_buffers())
                            })
                });
            if endpoint_committed && surfaces.iter().all(|surface| !surface.awaiting_frame) {
                return Ok(());
            }
            if ready && now >= next && !endpoint_committed {
                let started = *start.get_or_insert(now);
                let elapsed = now.duration_since(started);
                let finished = elapsed >= duration;
                let progress =
                    transition::coverage(elapsed, duration, self.state.config.transition);
                let amount = if outgoing { 1.0 - progress } else { progress };
                for surface in surfaces {
                    let geometry = Geometry {
                        scale: 1,
                        ..surface.geometry().expect("configured surface")
                    };
                    if surface
                        .transition_pixels
                        .as_ref()
                        .is_none_or(|(old, _, _)| *old != geometry)
                    {
                        surface.transition_pixels =
                            Some(overlay_buffers(&self.state.shm, geometry)?);
                    }
                    let (geometry, buffers, pool) = surface
                        .transition_pixels
                        .as_mut()
                        .expect("allocated buffers");
                    let buffer = buffers
                        .iter()
                        .find(|buffer| !buffer.slot().has_active_buffers())
                        .expect("released buffer");
                    transition::paint(
                        pool.canvas(buffer).expect("released canvas"),
                        geometry.width as usize,
                        &self.state.config,
                        self.direction,
                        amount,
                        outgoing,
                    );
                    let wl_surface = surface.layer.wl_surface();
                    buffer.attach_to(wl_surface)?;
                    wl_surface.damage_buffer(0, 0, geometry.width as i32, geometry.height as i32);
                    if !outgoing || !finished {
                        surface.request_frame(&qh);
                    }
                    surface.layer.commit();
                }
                if outgoing && finished {
                    self.queue.flush()?;
                    return Ok(());
                }
                let ticks = elapsed.as_nanos() / transition::FRAME.as_nanos();
                next = (started + transition::FRAME * (ticks as u32 + 1)).min(started + duration);
                endpoint_committed = finished;
            }
            let deadline = if ready && now < next && !endpoint_committed {
                next.min(limit)
            } else {
                limit
            };
            wait(&self.queue, Some(deadline), None)?;
        }
    }
}

type OverlayBuffers = (Geometry, [Buffer; 2], SlotPool);

fn overlay_buffers(shm: &Shm, geometry: Geometry) -> Result<OverlayBuffers> {
    let geometry = Geometry {
        scale: 1,
        ..geometry
    };
    let (buffers, pool) = allocate_buffers(shm, geometry, wl_shm::Format::Argb8888)?;
    Ok((geometry, buffers, pool))
}

fn wait(
    queue: &EventQueue<State>,
    deadline: Option<Instant>,
    visibility: Option<std::os::fd::BorrowedFd<'_>>,
) -> Result<()> {
    let mut events = PollFlags::IN;
    match queue.flush() {
        Ok(()) => {}
        Err(WaylandError::Io(error)) if error.kind() == io::ErrorKind::WouldBlock => {
            events |= PollFlags::OUT;
        }
        Err(error) => return Err(error.into()),
    }

    let Some(guard) = queue.prepare_read() else {
        return Ok(());
    };
    let mut fds =
        std::array::from_fn::<_, 2, _>(|_| PollFd::from_borrowed_fd(guard.connection_fd(), events));
    let len = if let Some(fd) = visibility {
        fds[1] = PollFd::from_borrowed_fd(fd, PollFlags::IN);
        2
    } else {
        1
    };
    match poll_until(&mut fds[..len], deadline) {
        Ok(_) => {}
        Err(rustix::io::Errno::INTR) => return Ok(()),
        Err(error) => return Err(error.into()),
    }
    if fds[0]
        .revents()
        .intersects(PollFlags::IN | PollFlags::HUP | PollFlags::ERR | PollFlags::NVAL)
    {
        match guard.read() {
            Ok(_) => {}
            Err(WaylandError::Io(error)) if error.kind() == io::ErrorKind::WouldBlock => {}
            Err(error) => return Err(error.into()),
        }
    }
    Ok(())
}

fn poll_until(fds: &mut [PollFd<'_>], deadline: Option<Instant>) -> rustix::io::Result<usize> {
    let timeout = deadline.map(|deadline| {
        let delay = deadline.saturating_duration_since(Instant::now());
        Timespec {
            tv_sec: delay.as_secs() as _,
            tv_nsec: delay.subsec_nanos().into(),
        }
    });
    poll(fds, timeout.as_ref())
}

#[derive(Default)]
struct VisibleTime {
    total: Duration,
    entered: Option<Instant>,
}

impl VisibleTime {
    fn update(&mut self, now: Instant, visible: bool) -> Option<Duration> {
        if visible {
            let entered = *self.entered.get_or_insert(now);
            return Some(self.total + now.duration_since(entered));
        }
        if let Some(entered) = self.entered.take() {
            self.total += now.duration_since(entered);
        }
        None
    }
}

struct State {
    overlay: bool,
    viewporter: Option<wp_viewporter::WpViewporter>,
    registry: RegistryState,
    outputs: OutputState,
    compositor: CompositorState,
    layer_shell: LayerShell,
    shm: Shm,
    wallpapers: Vec<Wallpaper>,
    config: Config,
    started: Instant,
    on_battery: bool,
    battery_hold: Option<Duration>,
    next_power_check: Instant,
    handler_error: Option<Box<dyn Error>>,
}

impl State {
    fn add_output(&mut self, qh: &QueueHandle<Self>, output: wl_output::WlOutput) -> Result<()> {
        let info = self.outputs.info(&output);
        let scale = info.as_ref().map_or(1, |info| info.scale_factor.max(1));
        let surface = self
            .compositor
            .create_surface_with_data(qh, None, scale, ());
        let viewport = self
            .viewporter
            .as_ref()
            .map(|manager| manager.get_viewport(&surface, qh, ()));
        let region = Region::new(&self.compositor)?;
        surface.set_input_region(Some(region.wl_region()));
        let layer = self.layer_shell.create_layer_surface(
            qh,
            surface,
            if self.overlay {
                Layer::Overlay
            } else {
                Layer::Background
            },
            Some(if self.overlay {
                "corridor-transition"
            } else {
                "corridor-ascii"
            }),
            Some(&output),
        );
        layer.set_anchor(Anchor::all());
        layer.set_size(0, 0);
        layer.set_exclusive_zone(-1);
        layer.set_keyboard_interactivity(KeyboardInteractivity::None);
        layer.commit();

        self.wallpapers.push(Wallpaper {
            output,
            layer,
            viewport,
            seed: info.as_ref().map_or(1, |info| info.id),
            scale,
            output_size: info.as_ref().and_then(logical_size),
            configured: None,
            awaiting_frame: false,
            next_frame: self.started,
            glass_due: Duration::ZERO,
            pixels: None,
            transition_pixels: None,
        });
        Ok(())
    }

    fn draw_ready(&mut self, qh: &QueueHandle<Self>, elapsed: Duration) -> Result<Option<Instant>> {
        let now = Instant::now();
        let checked_power = !self.config.reduce_motion
            && now >= self.next_power_check
            && self
                .wallpapers
                .iter()
                .any(|w| w.configured.is_some() && !w.awaiting_frame);
        if checked_power {
            self.on_battery = on_battery(Path::new("/sys/class/power_supply"));
            self.next_power_check = now + POWER_CHECK_INTERVAL;
        }

        let elapsed = if self.config.reduce_motion {
            Duration::ZERO
        } else {
            elapsed
        };
        let paused = self.on_battery && self.config.pause_on_battery;
        let elapsed = if paused {
            *self.battery_hold.get_or_insert(elapsed)
        } else {
            self.battery_hold = None;
            elapsed
        };
        let (kind, epoch) = self.config.scene_at(elapsed);
        let scene_time = elapsed - Duration::from_secs(self.config.cycle.as_secs() * epoch);
        let mut deadline = None;

        for wallpaper in &mut self.wallpapers {
            let Some(geometry) = wallpaper.geometry() else {
                continue;
            };
            let rebuild = wallpaper
                .pixels
                .as_ref()
                .is_none_or(|pixels| pixels.geometry != geometry || pixels.kind != kind);
            if wallpaper.awaiting_frame {
                continue;
            }
            if !rebuild {
                if self.config.reduce_motion {
                    continue;
                }
                if paused {
                    if checked_power {
                        wallpaper.request_frame(qh);
                        wallpaper.layer.commit();
                    } else {
                        keep_earliest(&mut deadline, self.next_power_check);
                    }
                    continue;
                }
                if now < wallpaper.next_frame {
                    keep_earliest(&mut deadline, wallpaper.next_frame);
                    continue;
                }
            }

            let scaled = kind.is_live();
            if scaled && wallpaper.viewport.is_none() {
                return Err("live wallpaper requires the Wayland viewporter protocol".into());
            }
            if rebuild {
                wallpaper.glass_due = if kind.is_live() || paused || self.config.reduce_motion {
                    scene_time
                } else {
                    scene_time + Duration::from_millis(650)
                };
                wallpaper.pixels = Some(Pixels::new(
                    &self.shm,
                    geometry,
                    &self.config,
                    kind,
                    wallpaper.seed.wrapping_add(epoch as u32),
                    scaled,
                )?);
            }

            let pixels = wallpaper.pixels.as_mut().expect("configured buffer");
            let Some(slot) = pixels
                .buffers
                .iter()
                .position(|buffer| !buffer.slot().has_active_buffers())
            else {
                // Buffer releases wake the Wayland fd.
                continue;
            };

            let buffer = &pixels.buffers[slot];
            let canvas = pixels.pool.canvas(buffer).expect("released buffer");
            let surface = wallpaper.layer.wl_surface();
            let changed = match &mut pixels.renderer {
                SceneRenderer::Live(renderer) => {
                    let time = if self.config.reduce_motion {
                        live::POSTER
                    } else {
                        scene_time
                    };
                    renderer.paint(time, canvas, |x, y, w, h| surface.damage_buffer(x, y, w, h))
                }
                SceneRenderer::Cells(renderer) => {
                    if rebuild && self.config.reduce_motion {
                        for _ in 1..kind.poster_steps() {
                            renderer.step();
                        }
                    }
                    let changed = renderer.step() != 0 || rebuild;
                    if changed {
                        renderer.paint(slot, canvas);
                        renderer.damage(|x, y, w, h| surface.damage_buffer(x, y, w, h));
                        renderer.mark_presented();
                    }
                    changed
                }
            };
            if changed {
                if scene_time >= wallpaper.glass_due {
                    if let Some(connector) = self
                        .outputs
                        .info(&wallpaper.output)
                        .and_then(|info| info.name)
                    {
                        let name = self.config.effect.map_or("cycle", Kind::name);
                        if let Err(error) = glass::scene(
                            &connector,
                            name,
                            (pixels.width, pixels.height),
                            (geometry.width, geometry.height),
                            canvas,
                        ) {
                            eprintln!("corridor-ascii: write glass texture: {error}");
                        }
                    }
                    wallpaper.glass_due = if kind.is_live() {
                        scene_time + Duration::from_secs(16)
                    } else {
                        Duration::MAX
                    };
                }
                if rebuild {
                    surface.set_buffer_scale(if scaled { 1 } else { geometry.scale });
                    if let Some(viewport) = &wallpaper.viewport {
                        if scaled {
                            viewport.set_destination(geometry.width as i32, geometry.height as i32);
                        } else {
                            viewport.set_destination(-1, -1);
                        }
                    }
                }
                buffer.attach_to(surface)?;
            }
            let mut fps = self.config.fps;
            if kind.is_live() {
                fps = fps.min(live::frame_rate(kind));
            }
            if self.on_battery {
                fps = fps.min(8);
            }
            let interval = Duration::from_nanos(1_000_000_000_u64.div_ceil(u64::from(fps)));
            wallpaper.next_frame = now + interval;
            if !self.config.reduce_motion {
                wallpaper.request_frame(qh);
            }
            wallpaper.layer.commit();
        }

        Ok(deadline)
    }

    fn wallpaper_for_surface(&mut self, surface: &wl_surface::WlSurface) -> Option<&mut Wallpaper> {
        self.wallpapers
            .iter_mut()
            .find(|wallpaper| wallpaper.layer.wl_surface() == surface)
    }
}

fn keep_earliest(deadline: &mut Option<Instant>, candidate: Instant) {
    *deadline = Some(deadline.map_or(candidate, |old| old.min(candidate)));
}

fn on_battery(path: &Path) -> bool {
    let Ok(supplies) = fs::read_dir(path) else {
        return false;
    };
    let mut offline = false;
    for supply in supplies.flatten() {
        let path = supply.path();
        let mut kind = [0; 32];
        let Ok(len) = File::open(path.join("type")).and_then(|mut file| file.read(&mut kind))
        else {
            continue;
        };
        if len == 0 || kind[..len].starts_with(b"Battery") {
            continue;
        }
        let mut online = [0; 1];
        if File::open(path.join("online"))
            .and_then(|mut file| file.read_exact(&mut online))
            .is_ok()
        {
            match online[0] {
                b'1' => return false,
                b'0' => offline = true,
                _ => {}
            }
        }
    }
    offline
}

struct Wallpaper {
    output: wl_output::WlOutput,
    layer: LayerSurface,
    viewport: Option<wp_viewport::WpViewport>,
    seed: u32,
    scale: i32,
    output_size: Option<(u32, u32)>,
    configured: Option<(u32, u32)>,
    awaiting_frame: bool,
    next_frame: Instant,
    glass_due: Duration,
    pixels: Option<Pixels>,
    transition_pixels: Option<OverlayBuffers>,
}

impl Drop for Wallpaper {
    fn drop(&mut self) {
        if let Some(viewport) = self.viewport.take() {
            viewport.destroy();
        }
    }
}

impl Wallpaper {
    fn geometry(&self) -> Option<Geometry> {
        let (mut width, mut height) = self.configured?;
        if width == 0 || height == 0 {
            let (output_width, output_height) = self.output_size?;
            if width == 0 {
                width = output_width;
            }
            if height == 0 {
                height = output_height;
            }
        }
        Some(Geometry {
            width,
            height,
            scale: self.scale,
        })
    }

    fn request_frame(&mut self, qh: &QueueHandle<State>) {
        if !self.awaiting_frame {
            let surface = self.layer.wl_surface();
            surface.frame(qh, FrameCallbackData(surface.clone()));
            self.awaiting_frame = true;
        }
    }
}

fn logical_size(info: &OutputInfo) -> Option<(u32, u32)> {
    let (width, height) = if let Some(size) = info.logical_size {
        size
    } else {
        let (mut width, mut height) = info.modes.iter().find(|mode| mode.current)?.dimensions;
        if matches!(
            info.transform,
            wl_output::Transform::_90
                | wl_output::Transform::_270
                | wl_output::Transform::Flipped90
                | wl_output::Transform::Flipped270
        ) {
            std::mem::swap(&mut width, &mut height);
        }
        let scale = info.scale_factor.max(1);
        (width / scale, height / scale)
    };
    (width > 0 && height > 0).then_some((width as u32, height as u32))
}

#[derive(Clone, Copy, PartialEq, Eq)]
struct Geometry {
    width: u32,
    height: u32,
    scale: i32,
}

enum SceneRenderer {
    Cells(Box<Renderer>),
    Live(Box<live::Surface>),
}

struct Pixels {
    geometry: Geometry,
    kind: Kind,
    width: u32,
    height: u32,
    buffers: [Buffer; 2],
    pool: SlotPool,
    renderer: SceneRenderer,
}

impl Pixels {
    fn new(
        shm: &Shm,
        geometry: Geometry,
        config: &Config,
        kind: Kind,
        seed: u32,
        scaled: bool,
    ) -> Result<Self> {
        let scale = geometry.scale as u32;
        let width = geometry
            .width
            .checked_mul(scale)
            .ok_or("wallpaper width overflow")?;
        let height = geometry
            .height
            .checked_mul(scale)
            .ok_or("wallpaper height overflow")?;
        let (source_width, source_height, interpolation) = if scaled {
            let (w, h) = live::size(kind, width, height);
            (w, h, live::interpolation(kind, (width, height), (w, h)))
        } else {
            (width, height, 1)
        };
        let (width, height) = (source_width * interpolation, source_height * interpolation);
        let (buffers, pool) = allocate_buffers(
            shm,
            Geometry {
                width,
                height,
                scale: 1,
            },
            wl_shm::Format::Xrgb8888,
        )?;
        let renderer = if kind.is_live() {
            SceneRenderer::Live(Box::new(live::Surface::new(
                kind,
                source_width,
                source_height,
                interpolation,
                config,
                seed,
            )))
        } else {
            let cell = config
                .cell
                .checked_mul(scale)
                .ok_or("wallpaper cell overflow")?;
            SceneRenderer::Cells(Box::new(Renderer::new(
                width, height, cell, config, kind, seed,
            )))
        };
        Ok(Self {
            geometry,
            kind,
            width,
            height,
            buffers,
            pool,
            renderer,
        })
    }
}

fn allocate_buffers(
    shm: &Shm,
    geometry: Geometry,
    format: wl_shm::Format,
) -> Result<([Buffer; 2], SlotPool)> {
    let scale = geometry.scale as u64;
    let width = i32::try_from(u64::from(geometry.width) * scale)?;
    let height = i32::try_from(u64::from(geometry.height) * scale)?;
    let stride = i32::try_from(i64::from(width) * 4)?;
    let bytes = u64::try_from(i64::from(stride) * i64::from(height))?;
    let pool_bytes = i32::try_from(bytes.next_multiple_of(64) * 2)?;
    let mut pool = SlotPool::new(pool_bytes as usize, shm)?;
    let buffers = [
        pool.create_buffer(width, height, stride, format)?.0,
        pool.create_buffer(width, height, stride, format)?.0,
    ];
    Ok((buffers, pool))
}

impl OutputHandler for State {
    fn output_state(&mut self) -> &mut OutputState {
        &mut self.outputs
    }

    fn new_output(&mut self, _: &Connection, qh: &QueueHandle<Self>, output: wl_output::WlOutput) {
        if let Err(error) = self.add_output(qh, output) {
            self.handler_error = Some(error);
        }
    }

    fn update_output(
        &mut self,
        _: &Connection,
        _: &QueueHandle<Self>,
        output: wl_output::WlOutput,
    ) {
        if let Some(info) = self.outputs.info(&output)
            && let Some(wallpaper) = self.wallpapers.iter_mut().find(|w| w.output == output)
        {
            wallpaper.output_size = logical_size(&info);
            wallpaper.scale = info.scale_factor.max(1);
        }
    }

    fn output_destroyed(
        &mut self,
        _: &Connection,
        _: &QueueHandle<Self>,
        output: wl_output::WlOutput,
    ) {
        self.wallpapers.retain(|w| w.output != output);
    }
}

impl CompositorHandler for State {
    fn scale_factor_changed(
        &mut self,
        _: &Connection,
        _: &QueueHandle<Self>,
        surface: &wl_surface::WlSurface,
        scale: i32,
    ) {
        if let Some(wallpaper) = self.wallpaper_for_surface(surface) {
            wallpaper.scale = scale.max(1);
        }
    }

    fn transform_changed(
        &mut self,
        _: &Connection,
        _: &QueueHandle<Self>,
        _: &wl_surface::WlSurface,
        _: wl_output::Transform,
    ) {
    }

    fn frame(
        &mut self,
        _: &Connection,
        _: &QueueHandle<Self>,
        surface: &wl_surface::WlSurface,
        _: u32,
    ) {
        if let Some(wallpaper) = self.wallpaper_for_surface(surface) {
            wallpaper.awaiting_frame = false;
        }
    }

    fn surface_enter(
        &mut self,
        _: &Connection,
        _: &QueueHandle<Self>,
        _: &wl_surface::WlSurface,
        _: &wl_output::WlOutput,
    ) {
    }

    fn surface_leave(
        &mut self,
        _: &Connection,
        _: &QueueHandle<Self>,
        _: &wl_surface::WlSurface,
        _: &wl_output::WlOutput,
    ) {
    }
}

impl LayerShellHandler for State {
    fn closed(&mut self, _: &Connection, _: &QueueHandle<Self>, layer: &LayerSurface) {
        self.wallpapers
            .retain(|wallpaper| &wallpaper.layer != layer);
    }

    fn configure(
        &mut self,
        _: &Connection,
        _: &QueueHandle<Self>,
        layer: &LayerSurface,
        configure: LayerSurfaceConfigure,
        _: u32,
    ) {
        if let Some(wallpaper) = self.wallpaper_for_surface(layer.wl_surface()) {
            wallpaper.configured = Some(configure.new_size);
        }
    }
}

impl ShmHandler for State {
    fn shm_state(&mut self) -> &mut Shm {
        &mut self.shm
    }
}

delegate_noop!(State: ignore wp_viewporter::WpViewporter);
delegate_noop!(State: ignore wp_viewport::WpViewport);
delegate_registry!(State);
impl ProvidesRegistryState for State {
    fn registry(&mut self) -> &mut RegistryState {
        &mut self.registry
    }

    registry_handlers![OutputState];
}

smithay_client_toolkit::delegate_dispatch2!(State);

#[cfg(test)]
mod tests {
    use std::{io::Write, thread};

    use super::*;

    #[test]
    fn hidden_time_does_not_advance_the_scene_or_rotation() {
        let start = Instant::now();
        let mut clock = VisibleTime::default();
        assert_eq!(clock.update(start, true), Some(Duration::ZERO));
        assert_eq!(clock.update(start + Duration::from_secs(3), false), None);
        assert_eq!(clock.update(start + Duration::from_secs(800), false), None);
        assert_eq!(
            clock.update(start + Duration::from_secs(1200), true),
            Some(Duration::from_secs(3))
        );
        assert_eq!(
            clock.update(start + Duration::from_secs(1204), true),
            Some(Duration::from_secs(7))
        );
    }

    #[test]
    fn indefinite_wait_wakes_on_fd_readiness() {
        let (reader, mut writer) = io::pipe().unwrap();
        let write_later = thread::spawn(move || {
            thread::sleep(Duration::from_millis(40));
            writer.write_all(b"1").unwrap();
        });
        let mut fds = [PollFd::new(&reader, PollFlags::IN)];
        assert_eq!(poll_until(&mut fds, None), Ok(1));
        assert!(fds[0].revents().contains(PollFlags::IN));
        write_later.join().unwrap();
    }

    #[test]
    fn one_shot_wait_wakes_at_deadline_without_fd_activity() {
        let (reader, _writer) = io::pipe().unwrap();
        let mut fds = [PollFd::new(&reader, PollFlags::IN)];
        let deadline = Instant::now() + Duration::from_millis(20);
        assert_eq!(poll_until(&mut fds, Some(deadline)), Ok(0));
        assert!(Instant::now() >= deadline);
        assert!(fds[0].revents().is_empty());
    }
}
