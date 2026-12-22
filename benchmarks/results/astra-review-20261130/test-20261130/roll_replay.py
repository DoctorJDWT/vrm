"""Invoke existing detector timing comparison only, without gesture builds or camera."""
import hashlib, importlib.util, pathlib, tempfile
ROOT = pathlib.Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location('temporal', ROOT/'benchmarks/camera/verify_temporal.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
cache = pathlib.Path(tempfile.gettempdir())/'vrm-temporal-qualification'
# Read-only cached input: do not download or mutate the shared cache.
for name, (_, digest) in m.ASSETS.items():
    m.require(hashlib.sha256((cache/name).read_bytes()).hexdigest() == digest, name+' hash mismatch')
m.require(hashlib.sha256(m.MODEL.read_bytes()).hexdigest() == '8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4', 'model hash mismatch')
m.cv2.setNumThreads(1)
print('OpenCV', m.cv2.__version__, 'NumPy', m.np.__version__, 'cache', cache, flush=True)
for repetition in range(1,4):
    print('REPETITION', repetition, flush=True)
    m.compare_roll(cache)
