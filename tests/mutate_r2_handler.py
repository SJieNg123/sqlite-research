"""Apply each handler mutation from the R2 interrogate round, run tests.test_r2_handler, restore.

Every mutation must make the tests fail. Run from the repo root: python3 -I tests/mutate_r2_handler.py"""
import shutil, subprocess, sys
H = "deployment/lambda/r2/handler.py"
MUT = {
 "e2e drops deliver": ('out["e2e_warm_us"] = None if q_us is None else out["deliver_us"] + q_us', 'out["e2e_warm_us"] = q_us'),
 "deliver_us forced 0": ('out["deliver_us"] = (time.monotonic_ns() - t0) / 1000.0', 'out["deliver_us"] = 0.0'),
 "delivery faked": ('delivered = _deliver(pm.addr, ENV.offset_array, len(ENV.offsets))', 'delivered = len(ENV.offsets)'),
 "oracle ignored": ('out["oracle_passed"] = (sqlite_error is None and hit == fq["expected_hit"]\n                            and digest == fq["expected_digest"])', 'out["oracle_passed"] = sqlite_error is None'),
 "pragmas ignored": ('cache_size=prag["cache_size"], mmap_size=mmap_size)', 'cache_size=0, mmap_size=0)'),
 "freshness ignored": ('rec["fresh_environment"] = ENV.invocations == 1', 'rec["fresh_environment"] = True'),
 "DONTNEED skipped": ('            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)\n    finally', '            pass\n    finally'),
 "init runs the first query": ('            self.pragma_readback = {', '            self.db.query(self.first_query["key"])\n            self.pragma_readback = {'),
 "cold gate dropped": ('and (rec["tmp_cold_verified"] or not cold_dropped))', ')'),
 "delivery validity ignored": ('and rec.get("oracle_passed") and rec.get("delivery_valid")', 'and rec.get("oracle_passed")'),
 "bind timed with the step": ('        hit, payload, q_us = ENV.db.query(fq["key"])\n', '        t_q = time.monotonic_ns()\n        hit, payload, q_us = ENV.db.query(fq["key"])\n        q_us = (time.monotonic_ns() - t_q) / 1000.0\n'),
}
orig = open(H).read()
bad = 0
try:
    for name, (a, b) in MUT.items():
        assert orig.count(a) == 1, name
        open(H, "w").write(orig.replace(a, b))
        r = subprocess.run([sys.executable, "-m", "unittest", "tests.test_r2_handler"], capture_output=True, text=True)
        caught = r.returncode != 0
        bad += not caught
        print(f"{'caught ' if caught else 'MISSED '} {name}: {r.stderr.strip().splitlines()[-1]}")
finally:
    open(H, "w").write(orig)
sys.exit(bad)
