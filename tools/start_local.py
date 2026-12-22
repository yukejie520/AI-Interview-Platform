"""Group 08: loopback launch only; never ships credentials, calls models or installs anything during --check."""
import argparse, hashlib, os, secrets, sys
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
RUBRIC = "910035fc0669904a84ecb96f5aa1cf8aac95f11f2b23cce5a9e5cbcbbb300c22"
INNER = "2dae1dbdee3a4bab926746323c3c92a3401c6be0fc7d633c21f95ecbcb842eed"
BANK = "e615d6ae789b883b8b77841d195a5e4b1e8640c8d5a179548291485f134bd101"

def configure_live(env):
    """Only an explicit live invocation may enable the externally backed model."""
    if env.get("ZHIMIAN_ENV", "dev").lower() == "test":
        raise SystemExit("The live launcher cannot run in test mode.")
    if (env.get("ZHIMIAN_LLM_PROVIDER") != "deepseek"
        or not env.get("ZHIMIAN_LLM_API_KEY", "").strip()
        or not env.get("ZHIMIAN_LLM_MODEL", "").strip()):
        raise SystemExit("Real interviews require the DeepSeek model and a securely supplied API key.")
    base = env.get("ZHIMIAN_LLM_API_BASE", "").rstrip("/")
    if base not in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}:
        raise SystemExit("Use the official DeepSeek HTTPS API base.")
    if env.get("ZHIMIAN_ASSESSMENT_PROVIDER_ENABLED") != "1":
        raise SystemExit("Set ZHIMIAN_ASSESSMENT_PROVIDER_ENABLED=1 after reviewing model use and fees.")
    if env.get("ZHIMIAN_WORKER_ENABLED", "true").lower() not in {"1", "true", "on", "yes", "t", "y"}:
        raise SystemExit("Real interviews require the local worker to be enabled.")
    if env.setdefault("ZHIMIAN_LLM_MAX_RETRIES","0") != "0" or env.setdefault("ZHIMIAN_REPORT_MAX_ATTEMPTS","1") != "1":
        raise SystemExit("Set ZHIMIAN_LLM_MAX_RETRIES=0 and ZHIMIAN_REPORT_MAX_ATTEMPTS=1.")

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    p.add_argument("--port", type=int, default=8000, help="loopback port; default matches the Vite proxy")
    p.add_argument("--live", action="store_true", help="operator has approved using the explicitly configured live providers")
    a = p.parse_args()
    bank = Path(os.environ.get("ZHIMIAN_QUESTION_BANK_PATH") or ROOT / "data/raw/知面_题库.xlsx").resolve()
    rubric = Path(os.environ.get("ZHIMIAN_FROZEN_RUBRIC_ZIP") or ROOT / "runtime/ZHIMIAN_P0_C00_R1_v1.2.1_FINAL_REVIEW.zip").resolve()
    for path, digest in ((bank,BANK),(rubric,RUBRIC)):
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise SystemExit(f"Missing or unapproved runtime file: {path.name}. Refusing startup.")
    with ZipFile(rubric) as z:
        if hashlib.sha256(z.read("ZHIMIAN_P0_C00_R1_v1.2.1_FINAL_REVIEW/rubric.json")).hexdigest() != INNER:
            raise SystemExit("Invalid frozen rubric")
    if a.check:
        print("OK: exact workbook and frozen evaluation archive. No services or provider calls were started.");return
    env = os.environ
    env["ZHIMIAN_QUESTION_BANK_PATH"],env["ZHIMIAN_FROZEN_RUBRIC_ZIP"]=str(bank),str(rubric)
    env["ZHIMIAN_SECRET_KEY"], env["ZHIMIAN_INTERNAL_TOKEN"]=secrets.token_urlsafe(48),secrets.token_urlsafe(48)
    if not a.live:
        raise SystemExit("No demo server is exposed. Pass --live after configuring the authorized provider, or --check for an offline file check.")
    configure_live(env)
    os.chdir(ROOT)
    sys.path[:0]=[str(ROOT/"backend"),str(ROOT)]
    import uvicorn
    uvicorn.run("app.main:app",host="127.0.0.1",port=a.port,workers=1)

if __name__ == "__main__":
    main()