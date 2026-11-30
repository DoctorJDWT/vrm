use super::{ms, report};
use std::{
    ffi::c_void,
    mem::MaybeUninit,
    thread,
    time::{Duration, Instant},
};
use windows::Win32::Foundation::E_FAIL;
use windows::{
    Win32::Foundation::S_OK,
    Win32::Graphics::{Direct3D11::*, Dxgi::Common::*},
    core::{Error, Interface, Result},
};

fn read<T: Copy>(context: &ID3D11DeviceContext, query: &ID3D11Query) -> Result<T> {
    let mut value = MaybeUninit::<T>::uninit();
    let start = Instant::now();
    while start.elapsed() < Duration::from_secs(5) {
        unsafe {
            let status = (context.vtable().GetData)(
                context.as_raw(),
                query.as_raw(),
                value.as_mut_ptr().cast(),
                size_of::<T>() as u32,
                D3D11_ASYNC_GETDATA_DONOTFLUSH.0 as u32,
            );
            status.ok()?;
            if status == S_OK {
                return Ok(value.assume_init());
            }
        }
        thread::sleep(Duration::from_millis(1));
    }
    Err(Error::new(E_FAIL, "GPU timestamp query timed out"))
}

pub fn run(device: &ID3D11Device, context: &ID3D11DeviceContext) -> Result<()> {
    let texture = |width, height, bind| {
        let desc = D3D11_TEXTURE2D_DESC {
            Width: width,
            Height: height,
            MipLevels: 1,
            ArraySize: 1,
            Format: DXGI_FORMAT_B8G8R8A8_UNORM,
            SampleDesc: DXGI_SAMPLE_DESC {
                Count: 1,
                Quality: 0,
            },
            BindFlags: bind,
            ..Default::default()
        };
        let mut value = None;
        unsafe {
            device.CreateTexture2D(&desc, None, Some(&mut value))?;
        }
        Ok::<_, Error>(value.unwrap())
    };
    let query = |kind| {
        let mut value = None;
        unsafe {
            device.CreateQuery(
                &D3D11_QUERY_DESC {
                    Query: kind,
                    MiscFlags: 0,
                },
                Some(&mut value),
            )?;
        }
        Ok::<_, Error>(value.unwrap())
    };
    let output = texture(7680, 4320, D3D11_BIND_RENDER_TARGET.0 as u32)?;
    let mut target = None;
    unsafe {
        device.CreateRenderTargetView(&output, None, Some(&mut target))?;
    }
    let target = target.unwrap();
    let geometry = [
        (3776, 2124, 1952, 1098),
        (1600, 900, 176, 1710),
        (1600, 900, 5904, 1710),
    ];
    let mut sources = Vec::with_capacity(3);
    let mut cached = Vec::with_capacity(3);
    for (p, &(w, h, _, _)) in geometry.iter().enumerate() {
        let src = texture(w, h, 0)?;
        let mut n = 42 + p as u32;
        let pixels: Vec<u32> = (0..w * h)
            .map(|_| {
                n ^= n << 13;
                n ^= n >> 17;
                n ^= n << 5;
                n
            })
            .collect();
        unsafe {
            context.UpdateSubresource(&src, 0, None, pixels.as_ptr() as *const c_void, w * 4, 0);
        }
        sources.push(src);
        cached.push(texture(w, h, 0)?);
    }
    const CHUNK: usize = 32;
    let starts: Vec<_> = (0..CHUNK)
        .map(|_| query(D3D11_QUERY_TIMESTAMP))
        .collect::<Result<_>>()?;
    let ends: Vec<_> = (0..CHUNK)
        .map(|_| query(D3D11_QUERY_TIMESTAMP))
        .collect::<Result<_>>()?;
    let disjoint = query(D3D11_QUERY_TIMESTAMP_DISJOINT)?;
    let (mut cpu, mut gpu) = (Vec::with_capacity(384), Vec::with_capacity(384));
    for batch in 0..14 {
        let mut timings = [0.0; CHUNK];
        unsafe {
            context.Begin(&disjoint);
            for f in 0..CHUNK {
                context.End(&starts[f]);
                let begin = Instant::now();
                for p in 0..geometry.len() {
                    context.CopySubresourceRegion(&cached[p], 0, 0, 0, 0, &sources[p], 0, None);
                }
                context.ClearRenderTargetView(&target, &[0.0, 0.0, 0.0, 1.0]);
                for (p, &(_, _, x, y)) in geometry.iter().enumerate() {
                    context.CopySubresourceRegion(&output, 0, x, y, 0, &cached[p], 0, None);
                }
                timings[f] = ms(begin.elapsed());
                context.End(&ends[f]);
            }
            context.End(&disjoint);
            context.Flush();
        }
        let clock: D3D11_QUERY_DATA_TIMESTAMP_DISJOINT = read(context, &disjoint)?;
        if batch < 2 || clock.Disjoint.as_bool() || clock.Frequency == 0 {
            continue;
        }
        for f in 0..CHUNK {
            let a: u64 = read(context, &starts[f])?;
            let b: u64 = read(context, &ends[f])?;
            if b < a {
                continue;
            }
            cpu.push(timings[f]);
            gpu.push((b - a) as f64 * 1000.0 / clock.Frequency as f64);
        }
    }
    report("8K CPU submission", &mut cpu);
    report("8K GPU timestamps", &mut gpu);
    Ok(())
}
