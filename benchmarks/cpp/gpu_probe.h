#pragma once

// Geometries and command order match the Rust and C# GPU probes.
template<class T> T queryData(ID3D11DeviceContext* context, ID3D11Query* query) {
    T data{};
    auto start=Clock::now();
    while (ms(Clock::now()-start)<5000) {
        HRESULT status=context->GetData(query,&data,sizeof data,D3D11_ASYNC_GETDATA_DONOTFLUSH);
        check(status);
        if (status==S_OK) return data;
        Sleep(1);
    }
    throw std::runtime_error("GPU timestamp query timed out");
}

void gpuProbe(ID3D11Device* device, ID3D11DeviceContext* context) {
    auto texture = [&](UINT w, UINT h, UINT bind=0) {
        D3D11_TEXTURE2D_DESC desc{};
        desc.Width=w; desc.Height=h; desc.ArraySize=1; desc.MipLevels=1;
        desc.Format=DXGI_FORMAT_B8G8R8A8_UNORM; desc.SampleDesc={1,0}; desc.BindFlags=bind;
        ID3D11Texture2D* raw=nullptr;
        check(device->CreateTexture2D(&desc,nullptr,&raw)); return Com<ID3D11Texture2D>(raw);
    };
    auto query = [&](D3D11_QUERY kind) {
        D3D11_QUERY_DESC desc{kind,0};
        ID3D11Query* raw=nullptr;
        check(device->CreateQuery(&desc,&raw)); return Com<ID3D11Query>(raw);
    };
    auto output=texture(7680,4320,D3D11_BIND_RENDER_TARGET);
    ID3D11RenderTargetView* rawView=nullptr;
    check(device->CreateRenderTargetView(output.get(),nullptr,&rawView));
    Com<ID3D11RenderTargetView> target(rawView);
    std::array<Com<ID3D11Texture2D>,3> src, cached;
    constexpr UINT widths[]{3776,1600,1600}, heights[]{2124,900,900};
    constexpr UINT x[]{1952,176,5904}, y[]{1098,1710,1710};
    for (size_t p=0;p<src.size();++p) {
        src[p]=texture(widths[p],heights[p]); cached[p]=texture(widths[p],heights[p]);
        std::vector<uint32_t> pixels(widths[p]*heights[p]);
        uint32_t n=42+uint32_t(p);
        for (auto& pixel:pixels) { n^=n<<13; n^=n>>17; n^=n<<5; pixel=n; }
        context->UpdateSubresource(src[p].get(),0,nullptr,pixels.data(),widths[p]*4,0);
    }
    constexpr size_t batchSize=32;
    std::array<Com<ID3D11Query>,batchSize> starts, ends;
    for (size_t f=0;f<batchSize;++f) {
        starts[f]=query(D3D11_QUERY_TIMESTAMP); ends[f]=query(D3D11_QUERY_TIMESTAMP);
    }
    auto disjoint=query(D3D11_QUERY_TIMESTAMP_DISJOINT);
    const float black[]{0,0,0,1};
    std::vector<double> cpu, gpu;
    cpu.reserve(384); gpu.reserve(384);
    for (int batch=0;batch<14;++batch) {
        std::array<double,batchSize> scratch{};
        context->Begin(disjoint.get());
        for (size_t f=0;f<batchSize;++f) {
            context->End(starts[f].get()); auto begin=Clock::now();
            for (size_t p=0;p<src.size();++p) context->CopySubresourceRegion(cached[p].get(),0,0,0,0,src[p].get(),0,nullptr);
            context->ClearRenderTargetView(target.get(),black);
            for (size_t p=0;p<src.size();++p) context->CopySubresourceRegion(output.get(),0,x[p],y[p],0,cached[p].get(),0,nullptr);
            scratch[f]=ms(Clock::now()-begin); context->End(ends[f].get());
        }
        context->End(disjoint.get()); context->Flush();
        auto timing=queryData<D3D11_QUERY_DATA_TIMESTAMP_DISJOINT>(context,disjoint.get());
        if (batch<2 || timing.Disjoint || !timing.Frequency) continue;
        for (size_t f=0;f<batchSize;++f) {
            auto a=queryData<UINT64>(context,starts[f].get()), b=queryData<UINT64>(context,ends[f].get());
            if (b<a) continue;
            gpu.push_back(double(b-a)*1000.0/double(timing.Frequency)); cpu.push_back(scratch[f]);
        }
    }
    report("8K CPU submission",cpu); report("8K GPU timestamps",gpu);
}
