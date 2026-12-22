"""Sequential bounded offscreen measurement runner; run with the webcam Python."""
import datetime, hashlib, json, os, pathlib, subprocess, sys, time
ROOT = pathlib.Path(__file__).resolve().parents[4]
OUT = pathlib.Path(__file__).resolve().parent
records = []
def run(name, args, timeout=60):
    start = datetime.datetime.now(datetime.timezone.utc).isoformat()
    before = time.perf_counter()
    with (OUT / (name + '.log')).open('w', encoding='utf-8') as log:
        process = subprocess.Popen(args, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], stdout=log, stderr=subprocess.STDOUT)
            process.wait()
            code = 'timeout'
    record = dict(name=name, command=args, cwd=str(ROOT), start_utc=start,
                  wall_seconds=time.perf_counter()-before, timeout_seconds=timeout, exit_code=code)
    records.append(record)
    (OUT/'commands.json').write_text(json.dumps(records, indent=2))
    print(json.dumps(record), flush=True)
    return code
def ps(name, script):
    return run(name, ['powershell', '-NoProfile', '-Command', script])
def snapshot(name):
    ps(name, 'Get-Date -Format o; Get-Process | Sort-Object CPU -Descending | Select-Object -First 25 Id,ProcessName,CPU,WorkingSet64 | Format-Table -AutoSize; nvidia-smi --query-gpu=name,driver_version,pstate,temperature.gpu,utilization.gpu,utilization.memory,memory.used --format=csv')
def hashes(name):
    paths = [ROOT/'benchmarks/csharp/Program.cs', ROOT/'benchmarks/csharp/GpuProbe.csproj', ROOT/'benchmarks/camera/verify_temporal.py', *list((ROOT/'prototypes/webcam').glob('*.py'))]
    (OUT/name).write_text(json.dumps({str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}, indent=2))
if __name__ == '__main__':
    run('git-start', ['git','status','--short'])
    run('head', ['git','rev-parse','HEAD'])
    run('dotnet-info', ['dotnet','--info'])
    ps('hardware', 'Get-CimInstance Win32_OperatingSystem | Select Caption,Version,BuildNumber,TotalVisibleMemorySize | Format-List; Get-CimInstance Win32_Processor | Select Name,NumberOfCores,NumberOfLogicalProcessors | Format-List; Get-CimInstance Win32_VideoController | Select Name,DriverVersion,CurrentHorizontalResolution,CurrentVerticalResolution,CurrentRefreshRate | Format-List; Get-Command dotnet,cargo,rustc,zig,python,nvidia-smi -ErrorAction SilentlyContinue | Select Name,Source | Format-Table -AutoSize')
    hashes('source-hashes-start.json')
    snapshot('contention-start')
    artifacts = OUT/'artifacts'
    code = run('gpu-build', ['dotnet','build','benchmarks/csharp/GpuProbe.csproj','-c','Release','--artifacts-path',str(artifacts)], 180)
    if code == 0:
        dll = artifacts/'bin/GpuProbe/release/GpuProbe.dll'
        (OUT/'gpu-binary-sha256.txt').write_text(hashlib.sha256(dll.read_bytes()).hexdigest())
        for i in range(1,4):
            snapshot(f'gpu-{i}-before')
            run(f'gpu-{i}', ['dotnet',str(dll),'RTX 5090'], 45)
            snapshot(f'gpu-{i}-after')
    run('roll-replay', [sys.executable,'-B',str(OUT/'roll_replay.py')], 180)
    snapshot('contention-end')
    hashes('source-hashes-end.json')
    run('git-end', ['git','status','--short'])
