#define NOMINMAX
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <roapi.h>
#include <winstring.h>
#include <d3d11_1.h>
#include <dxgi1_3.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <memory>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

using Clock = std::chrono::steady_clock;
template<class T> struct Release { void operator()(T* p) const { if (p) p->Release(); } };
template<class T> using Com = std::unique_ptr<T, Release<T>>;
void check(HRESULT result) {
    if (FAILED(result)) {
        char message[40];
        std::snprintf(message, sizeof message, "Windows API error 0x%08lX", (unsigned long)result);
        throw std::runtime_error(message);
    }
}
template<class T> Com<T> query(IUnknown* object, const GUID& iid = __uuidof(T)) {
    T* result = nullptr;
    check(object->QueryInterface(iid, reinterpret_cast<void**>(&result)));
    return Com<T>(result);
}
using Handle = std::unique_ptr<void, decltype([](void* p){ if (p) CloseHandle(p); })>;
template<class T> T winrtFunction(const char* name) {
    static auto module = LoadLibraryExW(L"combase.dll", nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
    auto address = module ? GetProcAddress(module, name) : nullptr;
    if (!address) throw std::runtime_error("Windows Runtime entry point unavailable");
    return reinterpret_cast<T>(address);
}
struct Apartment {
    decltype(&RoUninitialize) uninitialize = winrtFunction<decltype(&RoUninitialize)>("RoUninitialize");
    Apartment() { check(winrtFunction<decltype(&RoInitialize)>("RoInitialize")(RO_INIT_MULTITHREADED)); }
    ~Apartment() { uninitialize(); }
};
struct Size { int width, height; };
struct Item : IInspectable {
    virtual HRESULT STDMETHODCALLTYPE Name(HSTRING*) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetSize(Size*) = 0;
    virtual HRESULT STDMETHODCALLTYPE Closed(IUnknown*, int64_t*) = 0;
    virtual HRESULT STDMETHODCALLTYPE RemoveClosed(int64_t) = 0;
};
struct ItemInterop : IUnknown {
    virtual HRESULT STDMETHODCALLTYPE ForWindow(HWND, REFIID, void**) = 0;
    virtual HRESULT STDMETHODCALLTYPE ForMonitor(HMONITOR, REFIID, void**) = 0;
};
struct Frame : IInspectable {
    virtual HRESULT STDMETHODCALLTYPE Surface(IInspectable**) = 0;
    virtual HRESULT STDMETHODCALLTYPE Timestamp(int64_t*) = 0;
    virtual HRESULT STDMETHODCALLTYPE ContentSize(Size*) = 0;
};
struct FramePool : IInspectable {
    virtual HRESULT STDMETHODCALLTYPE Recreate(IInspectable*, int, int, Size) = 0;
    virtual HRESULT STDMETHODCALLTYPE Next(Frame**) = 0;
    virtual HRESULT STDMETHODCALLTYPE Arrived(IUnknown*, int64_t*) = 0;
    virtual HRESULT STDMETHODCALLTYPE RemoveArrived(int64_t) = 0;
    virtual HRESULT STDMETHODCALLTYPE CreateSession(Item*, IInspectable**) = 0;
};
struct PoolFactory : IInspectable {
    virtual HRESULT STDMETHODCALLTYPE CreateFreeThreaded(IInspectable*, int, int, Size, FramePool**) = 0;
};
struct Session : IInspectable { virtual HRESULT STDMETHODCALLTYPE Start() = 0; };
struct SessionRate : IInspectable {
    virtual HRESULT STDMETHODCALLTYPE GetInterval(int64_t*) = 0;
    virtual HRESULT STDMETHODCALLTYPE SetInterval(int64_t) = 0;
};
struct SurfaceAccess : IUnknown { virtual HRESULT STDMETHODCALLTYPE GetInterface(REFIID, void**) = 0; };
struct Closable : IInspectable { virtual HRESULT STDMETHODCALLTYPE Close() = 0; };
constexpr GUID itemInterop{0x3628e81b,0x3cac,0x4c60,{0xb7,0xf4,0x23,0xce,0x0e,0x0c,0x33,0x56}};
constexpr GUID itemId{0x79c3f95b,0x31f7,0x4ec2,{0xa4,0x64,0x63,0x2e,0xf5,0xd3,0x07,0x60}};
constexpr GUID poolFactoryId{0x589b103f,0x6bbc,0x5df5,{0xa9,0x91,0x02,0xe2,0x8b,0x3b,0x66,0xd5}};
constexpr GUID rateId{0x67c0ea62,0x1f85,0x5061,{0x92,0x5a,0x23,0x9b,0xe0,0xac,0x09,0xcb}};
constexpr GUID surfaceId{0xa9b3d012,0x3df2,0x4ee3,{0xb8,0xd1,0x86,0x95,0xf4,0x57,0xd3,0xc1}};
constexpr GUID closeId{0x30d5a829,0x7fa4,0x4026,{0x83,0xbb,0xd7,0x5b,0xae,0x4e,0xa9,0x9e}};
constexpr GUID agileId{0x94ea2b94,0xe9cc,0x49e0,{0xc0,0xff,0xee,0x64,0xca,0x8f,0x5b,0x90}};
extern "C" HRESULT WINAPI CreateDirect3D11DeviceFromDXGIDevice(IDXGIDevice*, IInspectable**);

template<class T> Com<T> factory(const wchar_t* className, const GUID& iid) {
    HSTRING name{};
    check(winrtFunction<decltype(&WindowsCreateString)>("WindowsCreateString")(className, static_cast<UINT32>(wcslen(className)), &name));
    T* result = nullptr;
    auto status = winrtFunction<decltype(&RoGetActivationFactory)>("RoGetActivationFactory")(name, iid, reinterpret_cast<void**>(&result));
    winrtFunction<decltype(&WindowsDeleteString)>("WindowsDeleteString")(name);
    check(status);
    return Com<T>(result);
}
struct EventHandler : IUnknown {
    std::atomic<ULONG> refs{1};
    Handle signal;
    std::shared_ptr<std::atomic<bool>> closed;
    EventHandler(HANDLE event, std::shared_ptr<std::atomic<bool>> closed = {}) : closed(std::move(closed)) {
        HANDLE owned = nullptr;
        if (!DuplicateHandle(GetCurrentProcess(),event,GetCurrentProcess(),&owned,0,FALSE,DUPLICATE_SAME_ACCESS))
            throw std::runtime_error("Could not retain the capture event");
        signal.reset(owned);
    }
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID iid, void** object) override {
        *object = nullptr;
        if (iid != __uuidof(IUnknown) && iid != agileId) return E_NOINTERFACE;
        *object = this;
        AddRef();
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++refs; }
    ULONG STDMETHODCALLTYPE Release() override { auto refsLeft = --refs; if (!refsLeft) delete this; return refsLeft; }
    virtual HRESULT STDMETHODCALLTYPE Invoke(IInspectable*, IInspectable*) {
        if (closed) closed->store(true);
        SetEvent(signal.get());
        return S_OK;
    }
};
struct Monitor { HMONITOR handle{}; RECT rect{}; };
LONG width(RECT r) { return r.right - r.left; }
LONG height(RECT r) { return r.bottom - r.top; }
RECT centered(RECT r, LONG w, LONG h) {
    if (w <= 0 || h <= 0 || w > width(r) || h > height(r)) throw std::runtime_error("Benchmark pane does not fit");
    LONG x = r.left + (width(r) - w) / 2, y = r.top + (height(r) - h) / 2;
    return {x,y,x+w,y+h};
}
Monitor monitor(int index) {
    struct Search { std::wstring name; Monitor value; } state{L"\\\\.\\DISPLAY"+std::to_wstring(index), {}};
    EnumDisplayMonitors(nullptr,nullptr, [](HMONITOR handle,HDC,LPRECT,LPARAM data) -> BOOL {
        auto& state = *reinterpret_cast<Search*>(data);
        MONITORINFOEXW info{};
        info.cbSize = sizeof info;
        if (GetMonitorInfoW(handle, reinterpret_cast<MONITORINFO*>(&info)) && state.name == info.szDevice) state.value = {handle, info.rcMonitor};
        return TRUE;
    }, reinterpret_cast<LPARAM>(&state));
    if (!state.value.handle) throw std::runtime_error("Display unavailable");
    return state.value;
}
struct Pane {
    Monitor monitor;
    RECT source, dest;
    std::shared_ptr<std::atomic<bool>> closed = std::make_shared<std::atomic<bool>>(false);
    Com<Item> item;
    Com<FramePool> pool;
    Com<IInspectable> session;
    Com<ID3D11Texture2D> image;
    int64_t arrivedToken{}, closedToken{}, stamp{};
    bool arrivedAttached{}, closedAttached{};
    int frames{}, superseded{};
    Clock::time_point dequeued;

    Pane(Monitor monitor, RECT source, RECT dest) : monitor(monitor), source(source), dest(dest) {}
    ~Pane() {
        if (arrivedAttached) pool->RemoveArrived(arrivedToken);
        if (closedAttached) item->RemoveClosed(closedToken);
        for (IUnknown* object : std::array<IUnknown*,2>{session.get(),pool.get()}) {
            if (!object) continue;
            Closable* close = nullptr;
            if (SUCCEEDED(object->QueryInterface(closeId, reinterpret_cast<void**>(&close)))) {
                close->Close(); close->Release();
            }
        }
    }
    void start(ID3D11Device* device, IInspectable* rtDevice, HANDLE signal, bool fast) {
        auto interop = factory<ItemInterop>(L"Windows.Graphics.Capture.GraphicsCaptureItem", itemInterop);
        Item* rawItem = nullptr;
        check(interop->ForMonitor(monitor.handle, itemId, reinterpret_cast<void**>(&rawItem)));
        item.reset(rawItem);
        Size size{};
        check(item->GetSize(&size));
        if (size.width != width(monitor.rect) || size.height != height(monitor.rect)) throw std::runtime_error("Capture bounds changed");
        auto poolStatics = factory<PoolFactory>(L"Windows.Graphics.Capture.Direct3D11CaptureFramePool", poolFactoryId);
        FramePool* frames = nullptr;
        check(poolStatics->CreateFreeThreaded(rtDevice, DXGI_FORMAT_B8G8R8A8_UNORM, 2, size, &frames));
        pool.reset(frames);
        IInspectable* rawSession = nullptr;
        check(pool->CreateSession(item.get(), &rawSession));
        session.reset(rawSession);
        if (fast) check(query<SessionRate>(session.get(), rateId)->SetInterval(0));
        Com<EventHandler> arrived(new EventHandler(signal));
        check(pool->Arrived(arrived.get(), &arrivedToken)); arrivedAttached = true;
        Com<EventHandler> ended(new EventHandler(signal, closed));
        check(item->Closed(ended.get(), &closedToken)); closedAttached = true;
        D3D11_TEXTURE2D_DESC desc{};
        desc.Width=width(source); desc.Height=height(source); desc.MipLevels=1; desc.ArraySize=1;
        desc.Format=DXGI_FORMAT_B8G8R8A8_UNORM; desc.SampleDesc={1,0};
        ID3D11Texture2D* texture = nullptr;
        check(device->CreateTexture2D(&desc,nullptr,&texture));
        image.reset(texture);
        check(static_cast<Session*>(session.get())->Start());
    }
    bool update(ID3D11DeviceContext* context) {
        Frame* raw = nullptr;
        check(pool->Next(&raw));
        Com<Frame> frame(raw);
        if (!frame) return false;
        raw = nullptr;
        check(pool->Next(&raw));
        if (raw) { frame.reset(raw); ++superseded; }
        dequeued = Clock::now();
        Size size{};
        check(frame->ContentSize(&size));
        if (size.width != width(monitor.rect) || size.height != height(monitor.rect)) throw std::runtime_error("Capture bounds changed");
        IInspectable* surface = nullptr;
        check(frame->Surface(&surface));
        Com<IInspectable> owningSurface(surface);
        auto access = query<SurfaceAccess>(surface, surfaceId);
        ID3D11Texture2D* rawTexture = nullptr;
        check(access->GetInterface(__uuidof(ID3D11Texture2D), reinterpret_cast<void**>(&rawTexture)));
        Com<ID3D11Texture2D> texture(rawTexture);
        D3D11_BOX box{UINT(source.left-monitor.rect.left),UINT(source.top-monitor.rect.top),0,
            UINT(source.right-monitor.rect.left),UINT(source.bottom-monitor.rect.top),1};
        context->CopySubresourceRegion(image.get(),0,0,0,0,texture.get(),0,&box);
        check(frame->Timestamp(&stamp));
        ++frames;
        return true;
    }
};

void report(const char* label,std::vector<double>& samples) {
    if (samples.empty()) return;
    std::sort(samples.begin(),samples.end());
    auto p = [&](size_t n) { return samples[(samples.size()*n+99)/100-1]; };
    std::printf("%s: p50 %.4f ms, p95 %.4f ms, p99 %.4f ms (%zu samples).\n",label,p(50),p(95),p(99),samples.size());
}
double ms(Clock::duration value) { return std::chrono::duration<double,std::milli>(value).count(); }

#include "gpu_probe.h"

void render(HWND window, Monitor output, std::vector<std::unique_ptr<Pane>>& panes, HANDLE stop, int seconds, bool producer, bool gpuOnly = false) {
    Apartment apartment;
    IDXGIFactory2* rawFactory = nullptr;
    check(CreateDXGIFactory1(__uuidof(IDXGIFactory2),reinterpret_cast<void**>(&rawFactory)));
    Com<IDXGIFactory2> dxgi(rawFactory);
    Com<IDXGIAdapter1> adapter;
    for (UINT a=0; !adapter; ++a) {
        IDXGIAdapter1* raw = nullptr;
        check(dxgi->EnumAdapters1(a,&raw));
        Com<IDXGIAdapter1> candidate(raw);
        for (UINT o=0; ; ++o) {
            IDXGIOutput* rawOutput=nullptr;
            if (FAILED(candidate->EnumOutputs(o,&rawOutput))) break;
            Com<IDXGIOutput> target(rawOutput);
            DXGI_OUTPUT_DESC desc{};
            check(target->GetDesc(&desc));
            if (desc.Monitor==output.handle) { adapter=std::move(candidate); break; }
        }
    }
    ID3D11Device* rawDevice=nullptr;
    ID3D11DeviceContext* rawContext=nullptr;
    D3D_FEATURE_LEVEL level=D3D_FEATURE_LEVEL_11_0;
    check(D3D11CreateDevice(adapter.get(),D3D_DRIVER_TYPE_UNKNOWN,nullptr,D3D11_CREATE_DEVICE_BGRA_SUPPORT,&level,1,
        D3D11_SDK_VERSION,&rawDevice,nullptr,&rawContext));
    Com<ID3D11Device> device(rawDevice);
    Com<ID3D11DeviceContext> context(rawContext);
    if (gpuOnly) { gpuProbe(device.get(),context.get()); return; }
    DXGI_SWAP_CHAIN_DESC1 desc{};
    desc.Width=producer?640:width(output.rect); desc.Height=producer?360:height(output.rect);
    desc.Format=DXGI_FORMAT_B8G8R8A8_UNORM; desc.SampleDesc={1,0};
    desc.BufferUsage=DXGI_USAGE_RENDER_TARGET_OUTPUT; desc.BufferCount=2;
    desc.Scaling=DXGI_SCALING_NONE; desc.SwapEffect=DXGI_SWAP_EFFECT_FLIP_DISCARD; desc.AlphaMode=DXGI_ALPHA_MODE_IGNORE;
    if (!producer) desc.Flags=DXGI_SWAP_CHAIN_FLAG_FRAME_LATENCY_WAITABLE_OBJECT;
    IDXGISwapChain1* rawSwap=nullptr;
    check(dxgi->CreateSwapChainForHwnd(device.get(),window,&desc,nullptr,nullptr,&rawSwap));
    Com<IDXGISwapChain1> swap(rawSwap);
    check(dxgi->MakeWindowAssociation(window,DXGI_MWA_NO_ALT_ENTER));
    ID3D11Texture2D* rawBack=nullptr;
    check(swap->GetBuffer(0,__uuidof(ID3D11Texture2D),reinterpret_cast<void**>(&rawBack)));
    Com<ID3D11Texture2D> back(rawBack);
    ID3D11RenderTargetView* rawView=nullptr;
    check(device->CreateRenderTargetView(back.get(),nullptr,&rawView));
    Com<ID3D11RenderTargetView> view(rawView);
    if (producer) {
        auto paint = query<ID3D11DeviceContext1>(context.get());
        std::array<D3D11_RECT,4> white{{{32,32,33,64},{34,32,35,64},{36,32,37,64},{38,32,39,64}}};
        const float whiteColor[]{1,1,1,1}, black[]{0,0,0,1};
        const D3D11_RECT blackPanel{32,32,40,64};
        int count=0;
        auto start=Clock::now();
        while (ms(Clock::now()-start)<seconds*1000.0 && WaitForSingleObject(stop,0)==WAIT_TIMEOUT) {
            float step=(count%31)/50.0f, color[]{0.2f+step,0.65f-step,0.35f,1};
            context->ClearRenderTargetView(view.get(),color);
            paint->ClearView(view.get(),black,&blackPanel,1);
            paint->ClearView(view.get(),whiteColor,white.data(),UINT(white.size()));
            check(swap->Present(1,0)); ++count;
        }
        std::printf("Source: %d presents.\n",count);
        return;
    }
    auto queue=query<IDXGISwapChain2>(swap.get());
    check(queue->SetMaximumFrameLatency(1));
    Handle ready(queue->GetFrameLatencyWaitableObject());
    Handle changed(CreateEventW(nullptr,FALSE,FALSE,nullptr));
    if (!ready || !changed) throw std::runtime_error("Could not create pacing events");
    auto deviceDxgi=query<IDXGIDevice>(device.get());
    IInspectable* rawRt=nullptr;
    check(CreateDirect3D11DeviceFromDXGIDevice(deviceDxgi.get(),&rawRt));
    Com<IInspectable> rtDevice(rawRt);
    MONITORINFOEXW info{}; info.cbSize=sizeof info;
    DEVMODEW mode{}; mode.dmSize=sizeof mode;
    bool fast=GetMonitorInfoW(output.handle,reinterpret_cast<MONITORINFO*>(&info)) &&
        EnumDisplaySettingsW(info.szDevice,ENUM_CURRENT_SETTINGS,&mode) && mode.dmDisplayFrequency>62;
    try {
        for (size_t i=0;i<panes.size();++i) panes[i]->start(device.get(),rtDevice.get(),changed.get(),i==0 && fast);
        HANDLE captureWait[]{stop,changed.get()}, presentWait[]{stop,ready.get()};
        bool pending=true, slot=false;
        int presented=0, center=0;
        int64_t lastStamp=-1;
        auto start=Clock::now();
        std::vector<double> delay, gaps;
        delay.reserve(8192); gaps.reserve(8192);
        Clock::time_point previous{};
        const float black[]{0,0,0,1};
        while (WaitForSingleObject(stop,0)==WAIT_TIMEOUT && ms(Clock::now()-start)<seconds*1000.0) {
            for (auto& pane:panes) if(pane->closed->load()) throw std::runtime_error("Capture source closed");
            if (ms(Clock::now()-start)>5000 &&
                std::any_of(panes.begin(),panes.end(),[](const auto& p){return p->frames==0;}))
                throw std::runtime_error("Capture did not start");
            if (!pending && !(pending=WaitForMultipleObjects(2,captureWait,FALSE,100)==WAIT_OBJECT_0+1)) continue;
            if (!slot && !(slot=WaitForMultipleObjects(2,presentWait,FALSE,100)==WAIT_OBJECT_0+1)) continue;
            pending=false;
            bool updated=false;
            for (auto& pane:panes) updated|=pane->update(context.get());
            if (!updated && presented) continue;
            context->ClearRenderTargetView(view.get(),black);
            for (auto& pane:panes) if(pane->frames)
                context->CopySubresourceRegion(back.get(),0,pane->dest.left,pane->dest.top,0,pane->image.get(),0,nullptr);
            auto submit=Clock::now();
            auto result=swap->Present(1,0); check(result); slot=false;
            if (result!=S_OK) continue;
            if (presented++ && gaps.size()<gaps.capacity()) gaps.push_back(ms(submit-previous));
            previous=submit;
            auto& main=*panes[0];
            if (main.frames && main.stamp!=lastStamp) {
                lastStamp=main.stamp; ++center;
                if(delay.size()<delay.capacity()) delay.push_back(ms(submit-main.dequeued));
            }
        }
        std::printf("Presented %d frames in %.2fs. Distinct center capture timestamps submitted: %d.\n",
            presented,ms(Clock::now()-start)/1000.0,center);
        for(auto& p:panes) std::printf("Source: %d captured, %d superseded.\n",p->frames,p->superseded);
        report("Center dequeue to Present call",delay);
        report("Present interval",gaps);
    } catch (...) { panes.clear(); throw; }
    panes.clear();
}

LRESULT CALLBACK windowProc(HWND window,UINT message,WPARAM wp,LPARAM lp) {
    auto stop=reinterpret_cast<HANDLE>(GetWindowLongPtrW(window,GWLP_USERDATA));
    switch(message) {
    case WM_HOTKEY:
    case WM_CLOSE:
        if(stop) SetEvent(stop);
        ShowWindow(window,SW_HIDE);
        return 0;
    case WM_APP: DestroyWindow(window); return 0;
    case WM_DESTROY: PostQuitMessage(0); return 0;
    default: return DefWindowProcW(window,message,wp,lp);
    }
}
int main(int argc,char** argv) {
    try {
        SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        if(argc==3 && std::string(argv[1])=="--gpu") {
            std::vector<std::unique_ptr<Pane>> unused;
            render(nullptr,monitor(std::stoi(argv[2])),unused,nullptr,0,false,true);
            return 0;
        }
        bool producer=argc==4 && std::string(argv[1])=="--producer";
        if(!producer && argc!=5) throw std::runtime_error("Usage: VrmCpp output center side-or-0 seconds");
        Monitor output=monitor(std::stoi(argv[producer?2:1]));
        int seconds=std::stoi(argv[producer?3:4]);
        if(seconds<1) throw std::runtime_error("Duration must be positive");
        std::vector<std::unique_ptr<Pane>> panes;
        auto r=output.rect;
        if(producer) r=centered(r,640,360);
        else {
            auto primary=monitor(std::stoi(argv[2]));
            if(primary.handle==output.handle) throw std::runtime_error("Choose different input and output displays");
            RECT dest=centered({0,0,width(r),height(r)},640,360);
            panes.push_back(std::make_unique<Pane>(primary,centered(primary.rect,640,360),dest));
            int side=std::stoi(argv[3]);
            if(side) {
                auto source=monitor(side);
                if(source.handle==output.handle || source.handle==primary.handle) throw std::runtime_error("Choose different displays");
                auto w=std::min(dest.left-16,width(source.rect));
                panes.push_back(std::make_unique<Pane>(source,centered(source.rect,w,360),centered({0,0,dest.left,height(r)},w,360)));
            }
        }
        auto instance=GetModuleHandleW(nullptr);
        WNDCLASSW klass{}; klass.hInstance=instance; klass.lpfnWndProc=windowProc; klass.lpszClassName=L"VrmCppBenchmark";
        if(!RegisterClassW(&klass)) throw std::runtime_error("Could not register window");
        auto window=CreateWindowExW(WS_EX_TOPMOST|WS_EX_TOOLWINDOW,klass.lpszClassName,L"VRM C++ benchmark",
            WS_POPUP,r.left,r.top,width(r),height(r),nullptr,nullptr,instance,nullptr);
        Handle stop(CreateEventW(nullptr,TRUE,FALSE,nullptr));
        if(!window || !stop) throw std::runtime_error("Could not create benchmark window");
        if(!producer && !RegisterHotKey(window,1,MOD_CONTROL|MOD_ALT|MOD_NOREPEAT,VK_F12)) throw std::runtime_error("Exit shortcut unavailable");
        SetWindowLongPtrW(window,GWLP_USERDATA,reinterpret_cast<LONG_PTR>(stop.get()));
        ShowWindow(window,SW_SHOWNOACTIVATE);
        int result=0;
        std::thread worker([&] {
            try { render(window,output,panes,stop.get(),seconds,producer); }
            catch(const std::exception& error) { std::fprintf(stderr,"%s\n",error.what()); result=1; }
            PostMessageW(window,WM_APP,0,0);
        });
        MSG message{};
        while(GetMessageW(&message,nullptr,0,0)>0) { TranslateMessage(&message); DispatchMessageW(&message); }
        SetEvent(stop.get()); worker.join();
        return result;
    } catch(const std::exception& error) { std::fprintf(stderr,"%s\n",error.what()); return 1; }
}
