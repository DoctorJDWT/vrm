use std::{
    ffi::c_void,
    os::windows::io::{AsRawHandle, BorrowedHandle},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    thread,
    time::{Duration, Instant},
};
use windows::{
    Foundation::{TimeSpan, TypedEventHandler},
    Graphics::{
        Capture::{
            Direct3D11CaptureFrame, Direct3D11CaptureFramePool, GraphicsCaptureItem,
            GraphicsCaptureSession,
        },
        DirectX::{Direct3D11::IDirect3DDevice, DirectXPixelFormat},
    },
    Win32::{
        Foundation::*,
        Graphics::{
            Direct3D::*,
            Direct3D11::*,
            Dxgi::{Common::*, *},
            Gdi::*,
        },
        System::{
            LibraryLoader::GetModuleHandleW,
            Threading::*,
            WinRT::{
                Direct3D11::{CreateDirect3D11DeviceFromDXGIDevice, IDirect3DDxgiInterfaceAccess},
                Graphics::Capture::IGraphicsCaptureItemInterop,
                RO_INIT_MULTITHREADED, RoInitialize, RoUninitialize,
            },
        },
        UI::{HiDpi::*, Input::KeyboardAndMouse::*, WindowsAndMessaging::*},
    },
    core::{BOOL, Interface, PCWSTR, Result, factory, w},
};

mod gpu;

struct Event(HANDLE);
impl Drop for Event {
    fn drop(&mut self) {
        unsafe {
            let _ = CloseHandle(self.0);
        }
    }
}
struct Apartment;
impl Drop for Apartment {
    fn drop(&mut self) {
        unsafe {
            RoUninitialize();
        }
    }
}
#[derive(Clone, Copy)]
struct Monitor {
    handle: usize,
    rect: RECT,
}
fn width(r: RECT) -> i32 {
    r.right - r.left
}
fn height(r: RECT) -> i32 {
    r.bottom - r.top
}
fn centered(r: RECT, w: i32, h: i32) -> RECT {
    let x = r.left + (width(r) - w) / 2;
    let y = r.top + (height(r) - h) / 2;
    RECT {
        left: x,
        top: y,
        right: x + w,
        bottom: y + h,
    }
}
fn monitor(index: u32) -> Result<Monitor> {
    let mut search = (
        format!(r"\\.\DISPLAY{index}")
            .encode_utf16()
            .collect::<Vec<_>>(),
        None,
    );
    unsafe extern "system" fn found(handle: HMONITOR, _: HDC, _: *mut RECT, data: LPARAM) -> BOOL {
        let search = unsafe { &mut *(data.0 as *mut (Vec<u16>, Option<Monitor>)) };
        let mut info = MONITORINFOEXW::default();
        info.monitorInfo.cbSize = size_of::<MONITORINFOEXW>() as u32;
        if unsafe { GetMonitorInfoW(handle, &mut info.monitorInfo).as_bool() }
            && info.szDevice.split(|&c| c == 0).next() == Some(search.0.as_slice())
        {
            search.1 = Some(Monitor {
                handle: handle.0 as usize,
                rect: info.monitorInfo.rcMonitor,
            });
        }
        TRUE
    }
    unsafe {
        EnumDisplayMonitors(
            None,
            None,
            Some(found),
            LPARAM((&mut search as *mut _) as isize),
        )
        .ok()?;
    }
    search
        .1
        .ok_or_else(|| windows::core::Error::new(E_INVALIDARG, "Display unavailable"))
}

struct Layout {
    monitor: Monitor,
    src: RECT,
    dst: RECT,
}
struct Pane {
    layout: Layout,
    item: GraphicsCaptureItem,
    pool: Direct3D11CaptureFramePool,
    session: GraphicsCaptureSession,
    arrived_token: Option<i64>,
    closed_token: Option<i64>,
    closed: Arc<AtomicBool>,
    image: ID3D11Texture2D,
    frames: u32,
    superseded: u32,
    stamp: i64,
    dequeued: Instant,
}
impl Drop for Pane {
    fn drop(&mut self) {
        if let Some(t) = self.arrived_token {
            let _ = self.pool.RemoveFrameArrived(t);
        }
        if let Some(t) = self.closed_token {
            let _ = self.item.RemoveClosed(t);
        }
        let _ = self.session.Close();
        let _ = self.pool.Close();
    }
}
impl Pane {
    fn start(
        layout: Layout,
        device: &ID3D11Device,
        rt_device: &IDirect3DDevice,
        signal: HANDLE,
        fast: bool,
    ) -> Result<Self> {
        unsafe {
            let interop: IGraphicsCaptureItemInterop =
                factory::<GraphicsCaptureItem, IGraphicsCaptureItemInterop>()?;
            let item: GraphicsCaptureItem =
                interop.CreateForMonitor(HMONITOR(layout.monitor.handle as *mut c_void))?;
            let size = item.Size()?;
            if size.Width != width(layout.monitor.rect)
                || size.Height != height(layout.monitor.rect)
            {
                return Err(windows::core::Error::new(E_FAIL, "Capture bounds changed"));
            }
            let image = texture(device, width(layout.src) as u32, height(layout.src) as u32)?;
            let pool = Direct3D11CaptureFramePool::CreateFreeThreaded(
                rt_device,
                DirectXPixelFormat::B8G8R8A8UIntNormalized,
                2,
                size,
            )?;
            let session = pool.CreateCaptureSession(&item)?;
            let closed = Arc::new(AtomicBool::new(false));
            let mut pane = Self {
                layout,
                item,
                pool,
                session,
                closed: closed.clone(),
                image,
                arrived_token: None,
                closed_token: None,
                frames: 0,
                superseded: 0,
                stamp: 0,
                dequeued: Instant::now(),
            };
            if fast {
                pane.session
                    .SetMinUpdateInterval(TimeSpan { Duration: 0 })?;
            }
            let signal = BorrowedHandle::borrow_raw(signal.0);
            let arrived_signal = signal
                .try_clone_to_owned()
                .map_err(|error| windows::core::Error::new(E_FAIL, error.to_string()))?;
            let closed_signal = signal
                .try_clone_to_owned()
                .map_err(|error| windows::core::Error::new(E_FAIL, error.to_string()))?;
            pane.arrived_token = Some(pane.pool.FrameArrived(&TypedEventHandler::new(
                move |_, _| SetEvent(HANDLE(arrived_signal.as_raw_handle())),
            ))?);
            pane.closed_token = Some(pane.item.Closed(&TypedEventHandler::new(move |_, _| {
                closed.store(true, Ordering::Release);
                SetEvent(HANDLE(closed_signal.as_raw_handle()))
            }))?);
            pane.session.StartCapture()?;
            Ok(pane)
        }
    }

    fn next(&self) -> Result<Option<Direct3D11CaptureFrame>> {
        let mut raw = std::ptr::null_mut();
        unsafe {
            (self.pool.vtable().TryGetNextFrame)(self.pool.as_raw(), &mut raw).ok()?;
            Ok((!raw.is_null()).then(|| Direct3D11CaptureFrame::from_raw(raw)))
        }
    }

    fn update(&mut self, context: &ID3D11DeviceContext) -> Result<bool> {
        let Some(first) = self.next()? else {
            return Ok(false);
        };
        let newer = self.next()?;
        if newer.is_some() {
            self.superseded += 1;
        }
        let frame = newer.as_ref().unwrap_or(&first);
        self.dequeued = Instant::now();
        let size = frame.ContentSize()?;
        let bounds = self.layout.monitor.rect;
        if size.Width != width(bounds) || size.Height != height(bounds) {
            return Err(windows::core::Error::new(E_FAIL, "Capture bounds changed"));
        }
        let area = self.layout.src;
        let src_box = D3D11_BOX {
            left: (area.left - bounds.left) as u32,
            top: (area.top - bounds.top) as u32,
            front: 0,
            right: (area.right - bounds.left) as u32,
            bottom: (area.bottom - bounds.top) as u32,
            back: 1,
        };
        unsafe {
            let surface = frame.Surface()?;
            let access: IDirect3DDxgiInterfaceAccess = surface.cast()?;
            let source: ID3D11Texture2D = access.GetInterface()?;
            context.CopySubresourceRegion(&self.image, 0, 0, 0, 0, &source, 0, Some(&src_box));
        }
        self.stamp = frame.SystemRelativeTime()?.Duration;
        self.frames += 1;
        Ok(true)
    }
}

unsafe fn texture(device: &ID3D11Device, w: u32, h: u32) -> Result<ID3D11Texture2D> {
    let desc = D3D11_TEXTURE2D_DESC {
        Width: w,
        Height: h,
        MipLevels: 1,
        ArraySize: 1,
        Format: DXGI_FORMAT_B8G8R8A8_UNORM,
        SampleDesc: DXGI_SAMPLE_DESC {
            Count: 1,
            Quality: 0,
        },
        ..Default::default()
    };
    let mut image = None;
    unsafe {
        device.CreateTexture2D(&desc, None, Some(&mut image))?;
    }
    Ok(image.unwrap())
}

fn report(name: &str, times: &mut [f64]) {
    if times.is_empty() {
        return;
    }
    times.sort_by(f64::total_cmp);
    let p = |percent: usize| times[(times.len() * percent).div_ceil(100) - 1];
    println!(
        "{name}: p50 {:.4} ms, p95 {:.4} ms, p99 {:.4} ms ({} samples).",
        p(50),
        p(95),
        p(99),
        times.len()
    );
}
fn ms(value: Duration) -> f64 {
    value.as_secs_f64() * 1000.0
}

fn render(
    window: HWND,
    output: Monitor,
    layouts: Vec<Layout>,
    stop: HANDLE,
    seconds: u64,
    gpu_only: bool,
) -> Result<()> {
    unsafe {
        RoInitialize(RO_INIT_MULTITHREADED)?;
        let _apartment = Apartment;
        let factory: IDXGIFactory2 = CreateDXGIFactory1()?;
        let mut adapter = None;
        for i in 0.. {
            let candidate = factory.EnumAdapters1(i)?;
            for o in 0.. {
                let Ok(target) = candidate.EnumOutputs(o) else {
                    break;
                };
                if target.GetDesc()?.Monitor.0 as usize == output.handle {
                    adapter = Some(candidate);
                    break;
                }
            }
            if adapter.is_some() {
                break;
            }
        }
        let mut device = None;
        let mut context = None;
        D3D11CreateDevice(
            &adapter.unwrap(),
            D3D_DRIVER_TYPE_UNKNOWN,
            HMODULE::default(),
            D3D11_CREATE_DEVICE_BGRA_SUPPORT,
            Some(&[D3D_FEATURE_LEVEL_11_0]),
            D3D11_SDK_VERSION,
            Some(&mut device),
            None,
            Some(&mut context),
        )?;
        let (device, context) = (device.unwrap(), context.unwrap());
        if gpu_only {
            return gpu::run(&device, &context);
        }
        let desc = DXGI_SWAP_CHAIN_DESC1 {
            Width: width(output.rect) as u32,
            Height: height(output.rect) as u32,
            Format: DXGI_FORMAT_B8G8R8A8_UNORM,
            SampleDesc: DXGI_SAMPLE_DESC {
                Count: 1,
                Quality: 0,
            },
            BufferUsage: DXGI_USAGE_RENDER_TARGET_OUTPUT,
            BufferCount: 2,
            Scaling: DXGI_SCALING_NONE,
            SwapEffect: DXGI_SWAP_EFFECT_FLIP_DISCARD,
            AlphaMode: DXGI_ALPHA_MODE_IGNORE,
            Flags: DXGI_SWAP_CHAIN_FLAG_FRAME_LATENCY_WAITABLE_OBJECT.0 as u32,
            ..Default::default()
        };
        let swap = factory.CreateSwapChainForHwnd(&device, window, &desc, None, None)?;
        factory.MakeWindowAssociation(window, DXGI_MWA_NO_ALT_ENTER)?;
        let queue: IDXGISwapChain2 = swap.cast()?;
        queue.SetMaximumFrameLatency(1)?;
        let ready = Event(queue.GetFrameLatencyWaitableObject());
        let changed = Event(CreateEventW(None, false, false, None)?);
        let back: ID3D11Texture2D = swap.GetBuffer(0)?;
        let mut target = None;
        device.CreateRenderTargetView(&back, None, Some(&mut target))?;
        let target = target.unwrap();
        let dxgi: IDXGIDevice = device.cast()?;
        let rt_device: IDirect3DDevice = CreateDirect3D11DeviceFromDXGIDevice(&dxgi)?.cast()?;
        let mut info = MONITORINFOEXW::default();
        info.monitorInfo.cbSize = size_of::<MONITORINFOEXW>() as u32;
        let mut mode = DEVMODEW {
            dmSize: size_of::<DEVMODEW>() as u16,
            ..Default::default()
        };
        let fast = GetMonitorInfoW(HMONITOR(output.handle as _), &mut info.monitorInfo).as_bool()
            && EnumDisplaySettingsW(
                PCWSTR(info.szDevice.as_ptr()),
                ENUM_CURRENT_SETTINGS,
                &mut mode,
            )
            .as_bool()
            && mode.dmDisplayFrequency > 62;
        let mut panes = Vec::with_capacity(layouts.len());
        for (i, layout) in layouts.into_iter().enumerate() {
            panes.push(Pane::start(
                layout,
                &device,
                &rt_device,
                changed.0,
                i == 0 && fast,
            )?);
        }
        let budget = Duration::from_secs(seconds);
        let started = Instant::now();
        let mut delay = Vec::with_capacity(8192);
        let mut gaps = Vec::with_capacity(8192);
        let mut previous = None;
        let (mut presented, mut center) = (0, 0);
        let mut last_stamp = None;
        let (mut pending, mut slot) = (true, false);
        while WaitForSingleObject(stop, 0) == WAIT_TIMEOUT && started.elapsed() < budget {
            if panes.iter().any(|pane| pane.closed.load(Ordering::Acquire)) {
                return Err(windows::core::Error::new(E_FAIL, "Capture source closed"));
            }
            if started.elapsed() > Duration::from_secs(5)
                && panes.iter().any(|pane| pane.frames == 0)
            {
                return Err(windows::core::Error::new(E_FAIL, "Capture did not start"));
            }
            if !pending {
                pending =
                    WaitForMultipleObjects(&[stop, changed.0], false, 100).0 == WAIT_OBJECT_0.0 + 1;
                if !pending {
                    continue;
                }
            }
            if !slot {
                slot =
                    WaitForMultipleObjects(&[stop, ready.0], false, 100).0 == WAIT_OBJECT_0.0 + 1;
                if !slot {
                    continue;
                }
            }
            pending = false;
            let mut updated = false;
            for pane in &mut panes {
                updated |= pane.update(&context)?;
            }
            if !updated && presented > 0 {
                continue;
            }
            context.ClearRenderTargetView(&target, &[0.0, 0.0, 0.0, 1.0]);
            for pane in &panes {
                if pane.frames == 0 {
                    continue;
                }
                let dst = pane.layout.dst;
                context.CopySubresourceRegion(
                    &back,
                    0,
                    dst.left as u32,
                    dst.top as u32,
                    0,
                    &pane.image,
                    0,
                    None,
                );
            }
            let submit = Instant::now();
            let result = swap.Present(1, DXGI_PRESENT(0));
            result.ok()?;
            slot = false;
            if result != S_OK {
                continue;
            }
            presented += 1;
            if let Some(last) = previous.replace(submit) {
                if gaps.len() < gaps.capacity() {
                    gaps.push(ms(submit - last));
                }
            }
            let main = &panes[0];
            if main.frames > 0 && Some(main.stamp) != last_stamp {
                last_stamp = Some(main.stamp);
                center += 1;
                if delay.len() < delay.capacity() {
                    delay.push(ms(submit - main.dequeued));
                }
            }
        }
        println!(
            "Presented {presented} frames in {:.2}s. Distinct center capture timestamps submitted: {center}.",
            started.elapsed().as_secs_f64()
        );
        for pane in &panes {
            println!(
                "Source: {} captured, {} superseded.",
                pane.frames, pane.superseded
            );
        }
        report("Center dequeue to Present call", &mut delay);
        report("Present interval", &mut gaps);
        Ok(())
    }
}

unsafe extern "system" fn window_proc(
    window: HWND,
    message: u32,
    wp: WPARAM,
    lp: LPARAM,
) -> LRESULT {
    unsafe {
        match message {
            WM_CLOSE | WM_HOTKEY => {
                let stop = HANDLE(GetWindowLongPtrW(window, GWLP_USERDATA) as _);
                let _ = SetEvent(stop);
                let _ = ShowWindow(window, SW_HIDE);
                LRESULT(0)
            }
            WM_APP => {
                let _ = DestroyWindow(window);
                LRESULT(0)
            }
            WM_DESTROY => {
                PostQuitMessage(0);
                LRESULT(0)
            }
            _ => DefWindowProcW(window, message, wp, lp),
        }
    }
}

fn run() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    let gpu_only = args.len() == 3 && args[1] == "--gpu";
    if !gpu_only && args.len() != 5 {
        return Err(windows::core::Error::new(
            E_INVALIDARG,
            "Usage: vrm-rust output center side-or-0 seconds",
        ));
    }
    let parse = |i: usize| {
        args[i]
            .parse::<u32>()
            .map_err(|_| windows::core::Error::new(E_INVALIDARG, "Expected integer arguments"))
    };
    unsafe {
        SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)?;
        if gpu_only {
            return render(
                HWND::default(),
                monitor(parse(2)?)?,
                Vec::new(),
                HANDLE::default(),
                0,
                true,
            );
        }
        let output = monitor(parse(1)?)?;
        let center = monitor(parse(2)?)?;
        let side = parse(3)?;
        let seconds = parse(4)? as u64;
        if center.handle == output.handle || seconds == 0 {
            return Err(windows::core::Error::new(
                E_INVALIDARG,
                "Choose different displays and a positive duration",
            ));
        }
        let rect = output.rect;
        if [rect, center.rect]
            .iter()
            .any(|r| width(*r) < 640 || height(*r) < 360)
        {
            return Err(windows::core::Error::new(
                E_INVALIDARG,
                "Benchmark pane does not fit",
            ));
        }
        let dest = centered(
            RECT {
                right: width(rect),
                bottom: height(rect),
                ..Default::default()
            },
            640,
            360,
        );
        let mut layouts = vec![Layout {
            monitor: center,
            src: centered(center.rect, 640, 360),
            dst: dest,
        }];
        if side != 0 {
            let source = monitor(side)?;
            if source.handle == output.handle || source.handle == center.handle {
                return Err(windows::core::Error::new(
                    E_INVALIDARG,
                    "Choose different displays",
                ));
            }
            let w = (dest.left - 16).min(width(source.rect));
            if w <= 0 || height(source.rect) < 360 {
                return Err(windows::core::Error::new(
                    E_INVALIDARG,
                    "Benchmark side pane does not fit",
                ));
            }
            layouts.push(Layout {
                monitor: source,
                src: centered(source.rect, w, 360),
                dst: centered(
                    RECT {
                        right: dest.left,
                        bottom: height(rect),
                        ..Default::default()
                    },
                    w,
                    360,
                ),
            });
        }
        let instance = HINSTANCE(GetModuleHandleW(None)?.0);
        let class = w!("VrmRustBenchmark");
        let wnd = WNDCLASSW {
            lpfnWndProc: Some(window_proc),
            hInstance: instance,
            lpszClassName: class,
            ..Default::default()
        };
        if RegisterClassW(&wnd) == 0 {
            return Err(windows::core::Error::from_thread());
        }
        let window = CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            class,
            w!("VRM Rust benchmark"),
            WS_POPUP,
            rect.left,
            rect.top,
            width(rect),
            height(rect),
            None,
            None,
            Some(instance),
            None,
        )?;
        let stop = Event(CreateEventW(None, true, false, None)?);
        RegisterHotKey(
            Some(window),
            1,
            MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
            VK_F12.0 as u32,
        )?;
        SetWindowLongPtrW(window, GWLP_USERDATA, stop.0.0 as _);
        let _ = ShowWindow(window, SW_SHOWNOACTIVATE);
        let (hwnd, stopped) = (window.0 as usize, stop.0.0 as usize);
        let worker = thread::spawn(move || {
            let window = HWND(hwnd as _);
            let result = std::panic::catch_unwind(|| {
                render(
                    window,
                    output,
                    layouts,
                    HANDLE(stopped as _),
                    seconds,
                    false,
                )
            })
            .unwrap_or_else(|_| Err(windows::core::Error::new(E_FAIL, "Render thread panicked")));
            let _ = PostMessageW(Some(window), WM_APP, WPARAM(0), LPARAM(0));
            result
        });
        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).0 > 0 {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        let _ = SetEvent(stop.0);
        worker
            .join()
            .map_err(|_| windows::core::Error::new(E_FAIL, "Render thread panicked"))?
    }
}

fn main() {
    if let Err(failure) = run() {
        eprintln!("{failure}");
        std::process::exit(1);
    }
}
