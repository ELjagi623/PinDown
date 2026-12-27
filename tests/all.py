"""Runs every test, a few at a time, each in a process of its own. What fails under load is run once more alone, and said so.
Run: python tests/all.py [name of a file ...]"""
import concurrent.futures
import glob
import os
import signal
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
AT_ONCE = max(2, min(5, (os.cpu_count() or 4) // 3))
WHOLE = {"test_extension", "test_ios"}    # each shares one browser, see browser.py: the whole file in one process, one start instead of many


def names(file):
    """Without loading the file here: some start servers."""
    code = "import sys,unittest,importlib;sys.path.insert(0,sys.argv[1]);" \
           "f=lambda s:[t for x in s for t in (f(x) if isinstance(x,unittest.TestSuite) else [x])];" \
           "m=importlib.import_module(sys.argv[2]);print('\\n'.join(t.id().split('.',1)[1] for t in " \
           "f(unittest.defaultTestLoader.loadTestsFromModule(m)) if type(t).__module__==sys.argv[2]))"
    r = subprocess.run([sys.executable, "-W", "ignore", "-c", code, HERE, file], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"{file} cannot be loaded\n{r.stderr[-2000:]}")
    return r.stdout.split()


def end(p):
    """With everything it has started, such as a browser."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    else:
        os.killpg(p.pid, signal.SIGKILL)
    p.communicate()


def run(test):
    file, name = test
    began = time.time()
    try:
        p = subprocess.Popen([sys.executable, "-W", "ignore", os.path.join(HERE, file + ".py"), *name.split()], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", start_new_session=True)
        words = p.communicate(timeout=150 if name else 400)[0]
        print(f"{'ok ' if not p.returncode else 'BAD'} {time.time() - began:5.0f} s  {file} {name}", flush=True)
        return test, p.returncode == 0, words, time.time() - began
    except subprocess.TimeoutExpired:
        end(p)
        print(f"BAD no end  {file} {name}", flush=True)
        return test, False, "no end", time.time() - began


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    files = [os.path.splitext(os.path.basename(f))[0] for f in sys.argv[1:] or sorted(glob.glob(os.path.join(HERE, "test_*.py")))]
    began, bad, shaky = time.time(), [], []
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        found = list(zip(files, pool.map(names, files)))
        tests = [(f, n) for f, all in found for n in ([""] if f in WHOLE else all)]
        results = list(pool.map(run, tests))
    for test, good, words, _ in results:
        if not good:
            test, good, again, _ = run(test)
            (shaky if good else bad).append((test, again if not good else words))
    for (file, name), words in bad:
        print(f"FAILED {file} {name}\n{words[-3000:]}\n")
    for (file, name), words in shaky:
        print(f"passed only when it ran alone: {file} {name}\n    " + "\n    ".join(words.strip().splitlines()[-14:]))
    print(f"{sum(len(all) for _, all in found)} tests, {len(bad)} failed, {len(shaky)} repeated, {time.time() - began:.0f} s")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
