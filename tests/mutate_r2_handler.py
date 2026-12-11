"""Apply each handler mutation (the R2 interrogate round, then the R3 dispatch-plan port), run tests.test_r2_handler, restore.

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
 # R3 dispatch plans: timing boundaries
 "plan: t0 after fg delivery": ('        t_fg = time.monotonic_ns()\n', '        t_fg = t0 = time.monotonic_ns()\n'),
 "plan: helper joined inside the window": ('        fg_accepted = fg.deliver(pm.addr) if fg else 0\n', '        fg_accepted = fg.deliver(pm.addr) if fg else 0\n        if helper:\n            helper.thread.join()\n'),
 "plan: oracle digested between queries": ('            answers.append((hit, payload))\n', '            answers.append((hit, payload))\n            oracle.digest_payload(hit, payload)\n'),
 "plan: m ignored": ('self.queries = bundle["queries"][w][s][:self.point["m"]]', 'self.queries = bundle["queries"][w][s][:1]'),
 # R3 dispatch plans: validity
 "plan: only the first query's oracle": ('for i, (q, a) in enumerate(zip(ENV.queries, answers), 1)', 'for i, (q, a) in enumerate(zip(ENV.queries[:1], answers[:1]), 1)'),
 "plan: fg acceptance ignored": ('fg_ok = fg_accepted == out["fg_calls"]', 'fg_ok = True'),
 "plan: bg acceptance ignored": ('bg_ok = helper.error is None and helper.accepted == bg.calls', 'bg_ok = helper.error is None'),
 "plan: lead rule ignored": ('    if rec.get("lead_valid") is False:', '    if False:'),
 "plan: request helper may start before t0": ('else out["helper_start_us"] >= 0)', 'else True)'),
 "plan: init lead not checked": ('out["lead_actual_us"] >= plan["bg_lead_us"] if plan["bg_start"] == "init"', 'True if plan["bg_start"] == "init"'),
 # R3 dispatch plans: behavior
 "plan: chunk_pages fixed at 32": ('lengths[-1] < chunk_pages * 4096', 'lengths[-1] < 32 * 4096'),
 "plan: chunks not cut": ('o == starts[-1] + lengths[-1] and lengths[-1] < chunk_pages * 4096', 'o == starts[-1] + lengths[-1]'),
 "plan: request helper woken in init": ('if self.helper and plan["bg_start"] == "init":', 'if self.helper:'),
 "plan: init does not wait the lead": ('until = self.helper.start_ns + plan["bg_lead_us"] * 1000', 'until = self.helper.start_ns'),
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
