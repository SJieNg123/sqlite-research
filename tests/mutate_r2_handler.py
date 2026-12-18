"""Apply each handler mutation (the R2 interrogate round, then the R3 dispatch-plan port), run tests.test_r2_handler, restore.

Every mutation must make the tests fail. Run from the repo root: python3 -I tests/mutate_r2_handler.py"""
import shutil, subprocess, sys
H = "deployment/lambda/r2/handler.py"
_h = open(H).read()
_QUERIES = '        self.queries = bundle["queries"][w][s][:self.point["m"]]\n'
_RESET = "            lap = time.monotonic_ns()\n"
_ARR = "            if plan is None:\n                self.offset_array = (ctypes.c_uint64 * len(self.offsets))(*self.offsets)\n"
_FGBG = '                self.fg_hints, self.bg_hints = hint("fg"), hint("bg")\n'
_IFPLAN = "            if plan is not None:\n"
_HB = "            self.hint_build_us, _ = _lap(lap)\n"
_MAN = ('            with open(os.path.join(TASK_ROOT, "MANIFEST.txt"), "rb") as f:\n'
        '                self.manifest_sha256 = hashlib.sha256(f.read()).hexdigest()\n')
_FQ = '            self.first_query = bundle["first_query"][w][s]\n'
_PARSE_END = '            self.bundle_parse_us, lap = _lap(lap)\n'
_WSL = '            w, s, label = self.point["workload"], str(self.point["seed"]), self.point["label"]\n'
_offsets_block = _h[_h.index(_RESET + '            plan = self.point.get("plan")'):_h.index(_ARR)]
_span = _h[_h.index("            self.hint_build_us, _ = _lap(lap)\n"):_h.index("        self.helper = Helper(")]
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
 "plan: helper joined inside the window": ('        fg_accepted = fg.deliver(pm.addr, fg_first, fg_last) if fg else 0\n', '        fg_accepted = fg.deliver(pm.addr, fg_first, fg_last) if fg else 0\n        if helper:\n            helper.thread.join()\n'),
 "plan: oracle digested between queries": ('            answers.append((hit, payload))\n', '            answers.append((hit, payload))\n            oracle.digest_payload(hit, payload)\n'),
 "plan: m ignored": ('self.queries = bundle["queries"][w][s][:self.point["m"]]', 'self.queries = bundle["queries"][w][s][:1]'),
 "plan: request helper woken before t0": ('        t0 = time.monotonic_ns()\n        if helper and plan["bg_start"] == "request":\n            helper.wake()\n', '        if helper and plan["bg_start"] == "request":\n            helper.wake()\n        t0 = time.monotonic_ns()\n'),
 "plan: request helper woken after fg hints": ('        if helper and plan["bg_start"] == "request":\n            helper.wake()\n        fg_accepted = fg.deliver(pm.addr, fg_first, fg_last) if fg else 0\n', '        fg_accepted = fg.deliver(pm.addr, fg_first, fg_last) if fg else 0\n        if helper and plan["bg_start"] == "request":\n            helper.wake()\n'),
 "plan: helper end taken in Python": ('            self.accepted = self.hints.deliver(self.pm.addr, self.first, self.last)\n', '            self.accepted = self.hints.deliver(self.pm.addr, self.first, self.last)\n            self.last.value = time.monotonic_ns()\n'),
 "plan: init lead counted from the wake": ('until = self.helper.first.value + plan["bg_lead_us"] * 1000', 'until = self.helper.wake_ns + plan["bg_lead_us"] * 1000'),
 # R3 dispatch plans: validity
 "plan: only the first query's oracle": ('for i, (q, a) in enumerate(zip(ENV.queries, answers), 1)', 'for i, (q, a) in enumerate(zip(ENV.queries[:1], answers[:1]), 1)'),
 "plan: sqlite error and missing answers ignored": ('out["oracle_passed"] = sqlite_error is None and len(answers) == len(ENV.queries) and not failed', 'out["oracle_passed"] = not failed'),
 "plan: fg acceptance ignored": ('fg_ok = fg_accepted == out["fg_calls"]', 'fg_ok = True'),
 "plan: bg acceptance ignored": ('bg_ok = helper.error is None and helper.accepted == bg.calls', 'bg_ok = helper.error is None'),
 "plan: helper error ignored": ('bg_ok = helper.error is None and helper.accepted == bg.calls', 'bg_ok = helper.error is not None or helper.accepted == bg.calls'),
 "plan: lead rule ignored": ('    if rec.get("lead_valid") is False:', '    if False:'),
 "plan: request wake not checked": ('lead_ok = 0 <= out["helper_wake_us"] <= before', 'lead_ok = True'),
 "plan: later wake hides an early one": ('        if self.wake_ns is None:   # the first wake counts; a later one cannot hide an early one\n            self.wake_ns', '        if True:\n            self.wake_ns'),
 "plan: init lead not checked": ('lead_ok = out["lead_actual_us"] is not None and out["lead_actual_us"] >= plan["bg_lead_us"]', 'lead_ok = True'),
 # R3 dispatch plans: behavior
 "plan: chunk_pages fixed at 32": ('lengths[-1] < chunk_pages * 4096', 'lengths[-1] < 32 * 4096'),
 "plan: chunks not cut": ('o == starts[-1] + lengths[-1] and lengths[-1] < chunk_pages * 4096', 'o == starts[-1] + lengths[-1]'),
 "plan: bg ignores chunk_pages": ('plan[side + "_hint"], plan["chunk_pages"])', 'plan[side + "_hint"], plan["chunk_pages"] if side == "fg" else 32)'),
 "plan: bg hint form ignored": ('plan[side + "_hint"], plan["chunk_pages"])', '"chunked" if side == "bg" else plan[side + "_hint"], plan["chunk_pages"])'),
 "plan: request helper woken in init": ('if self.helper and plan["bg_start"] == "init":', 'if self.helper:'),
 "plan: init does not wait the lead": ('until = self.helper.first.value + plan["bg_lead_us"] * 1000', 'until = self.helper.first.value'),
 # R3 dispatch plans: parsing
 "plan: negative lead accepted": ('or not _is_int(pl["bg_lead_us"]) or pl["bg_lead_us"] < 0:', 'or not _is_int(pl["bg_lead_us"]):'),
 "plan: bg_start or a lead without bg accepted": ('if pl["bg_start"] is not None or not _is_int(pl["bg_lead_us"]) or pl["bg_lead_us"] != 0:', 'if False:'),
 "plan: non-integer zero lead without bg accepted": ('or not _is_int(pl["bg_lead_us"]) or pl["bg_lead_us"] != 0:', 'or pl["bg_lead_us"] != 0:'),
 # init laps
 "laps: Hints built after the build lap": (_FGBG + _HB, _HB + _IFPLAN + _FGBG),
 "laps: sha256 outside the read lap": ('            self.bundle_sha256 = hashlib.sha256(raw).hexdigest()\n            self.bundle_read_us, lap = _lap(lap)\n', '            self.bundle_read_us, lap = _lap(lap)\n            self.bundle_sha256 = hashlib.sha256(raw).hexdigest()\n'),
 "laps: parse_point outside the parse lap": ('            self.point = parse_point(os.environ["R2_POINT"], bundle)\n            self.bundle_parse_us, lap = _lap(lap)\n', '            self.bundle_parse_us, lap = _lap(lap)\n            self.point = parse_point(os.environ["R2_POINT"], bundle)\n'),
 "laps: hint_build_us recorded as None": ('"hint_build_us": ENV.hint_build_us', '"hint_build_us": None'),
 "laps: hint_build_us recorded as 0": ('"hint_build_us": ENV.hint_build_us', '"hint_build_us": 0.0'),
 "laps: bundle_read_us dropped from the record": ('"bundle_read_us": ENV.bundle_read_us, ', ''),
 "laps: bundle_parse_us dropped from the record": ('"bundle_parse_us": ENV.bundle_parse_us,\n', '\n'),
 "laps: hint_build_us dropped from the record": ('           "hint_build_us": ENV.hint_build_us,\n', ''),
 "laps: lap starts before the /proc read": ("        t0 = time.monotonic_ns()\n        rb0 = _read_bytes()\n        lap = time.monotonic_ns()\n", "        t0 = lap = time.monotonic_ns()\n        rb0 = _read_bytes()\n"),
 "laps: offsets and bounds check outside the build lap": (_offsets_block + _ARR, _offsets_block.replace(_RESET, "", 1) + _RESET + _ARR),
 "laps: MANIFEST hashing inside the build lap": (_HB + _MAN, _MAN + _HB),
 "laps: first_query lookup inside the build lap": (_FQ + _RESET, _FQ),
 "laps: first_query lookup inside the parse lap": (_PARSE_END + _WSL + _FQ, _WSL + _FQ + _PARSE_END),
 "laps: bundle open and read outside the read lap": ("                raw = f.read()\n", "                raw = f.read()\n" + _RESET),
 "laps: json.loads outside the parse lap": ("            bundle = json.loads(raw)\n", "            bundle = json.loads(raw)\n" + _RESET),
 "laps: bg Hints built after the build lap": (_FGBG + _HB, '                self.fg_hints = hint("fg")\n' + _HB + _IFPLAN + '                self.bg_hints = hint("bg")\n'),
 "laps: queries slice inside the build lap": (_span, "            if plan is not None:\n        " + _QUERIES + _span.replace(_QUERIES, "")),
 "laps: plan points build offset_array again": (_ARR + "            else:", "            self.offset_array = (ctypes.c_uint64 * sum(map(len, sets.values())))(*[o for offsets in sets.values() for o in offsets])\n" + _IFPLAN.rstrip("\n")),
 "laps: plan offsets not checked for integers": ("collections.deque(map(operator.index, offsets), maxlen=0)", "pass"),
 "laps: Hints compute their set's offsets a second time": ("Hints(sets[side], ", "Hints(plan_offsets(bundle, w, s, plan[side]), "),
 # deliver.c
 ("C: a chunked hint asks for its first page only", "deliver.c"): ('madvise((char *)mapping + starts[i], lengths[i], MADV_WILLNEED)', 'madvise((char *)mapping + starts[i], 4096, MADV_WILLNEED)'),
}
FILES = {H: open(H).read(), "deployment/lambda/r2/deliver.c": open("deployment/lambda/r2/deliver.c").read()}
bad = 0
try:
    for key, (a, b) in MUT.items():
        name, path = key if isinstance(key, tuple) else (key, H)
        path = path if "/" in path else f"deployment/lambda/r2/{path}"
        orig = FILES[path]
        assert orig.count(a) == 1, name
        open(path, "w").write(orig.replace(a, b))
        try:
            r = subprocess.run([sys.executable, "-m", "unittest", "tests.test_r2_handler"], capture_output=True, text=True)
        finally:
            open(path, "w").write(orig)
        caught = r.returncode != 0
        bad += not caught
        print(f"{'caught ' if caught else 'MISSED '} {name}: {r.stderr.strip().splitlines()[-1]}")
finally:
    for path, text in FILES.items():
        open(path, "w").write(text)
sys.exit(bad)
