"""Name and describe an R2 Lambda results directory the CLAUDE.md way.

results/<date>-<git-sha>-<config-hash>/ with config.txt laid out as
scripts/run_r1.sh writes it: "git <sha>", the CONFIG lines, "config_hash <hash>",
where the hash is the first 12 hex digits of sha256 over the CONFIG lines. Here
CONFIG names the platform, the lambda.conf settings and every file of the
deployed package, all read from the MANIFEST.txt inside the zip that was
deployed, and the zip's CodeSha256. The zip must hash to that CodeSha256.

Usage: python3 -I deployment/lambda/r2/results_dir.py ZIP CODE_SHA256 YYYYMMDD [--write]
  prints the directory; --write creates it and its config.txt
"""
import base64
import hashlib
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def describe(zip_path, code_sha256, date):
    with open(zip_path, "rb") as f:
        got = base64.b64encode(hashlib.sha256(f.read()).digest()).decode()
    if got != code_sha256:
        raise SystemExit(f"{zip_path} has CodeSha256 {got}, not {code_sha256}")
    with zipfile.ZipFile(zip_path) as z:
        manifest = z.read("MANIFEST.txt").decode().splitlines()
    fields = {l.split()[0]: l.split(None, 1)[1] for l in manifest if l.split()[0] in ("kind", "git_head")}
    if " " in fields["git_head"]:
        raise SystemExit(f"package built from uncommitted files: {fields['git_head']}")
    config = ["platform aws-lambda", f"kind {fields['kind']}"]
    config += [l.split(None, 1)[1].replace("=", " ", 1) for l in manifest if l.startswith("lambda ")]
    config += [f"{l.split()[1]} {l.split()[0]}" for l in manifest
               if len(l.split()) == 2 and len(l.split()[0]) == 64]
    config.append(f"code_sha256 {code_sha256}")
    config_hash = hashlib.sha256(("\n".join(config) + "\n").encode()).hexdigest()[:12]
    name = f"results/{date}-{fields['git_head'][:12]}-{config_hash}"
    text = "\n".join([f"git {fields['git_head']}", *config, f"config_hash {config_hash}"]) + "\n"
    return name, text


def main():
    zip_path, code_sha256, date = sys.argv[1:4]
    name, text = describe(zip_path, code_sha256, date)
    if "--write" in sys.argv[4:]:
        out = os.path.join(ROOT, name)
        os.makedirs(out, exist_ok=False)
        with open(os.path.join(out, "config.txt"), "w") as f:
            f.write(text)
    print(name)
    sys.stdout.write(text)


if __name__ == "__main__":
    main()
