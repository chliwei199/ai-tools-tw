import hashlib
import json
import os
from datetime import date
from pathlib import Path

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
TOOLS_PATH = ROOT / "src" / "data" / "tools.json"
SNAP_DIR = ROOT / "src" / "data" / "snapshots"
REPORT_PATH = ROOT / "agent" / "last_report.md"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,zh-TW;q=0.8",
}


def fetch_clean_text(url: str) -> tuple[str | None, str]:
    resp = requests.get(url, headers=HEADERS, timeout=20)
    if resp.status_code == 403:
        return None, "blocked_403"
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = " ".join(soup.get_text(separator=" ").split())
    return text[:12000], "ok"


def summarize_diff_with_llm(name: str, old_text: str, new_text: str) -> str:
    api_key = os.getenv("LLM_API_KEY")
    base_url = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.getenv("LLM_MODEL", "gpt-4o-mini")
    if not api_key:
        return "（未設定 LLM_API_KEY，偵測到頁面文字異動，請人工確認官網。）"

    prompt = (
        f"你是 AI 工具價格查核員。以下是 {name} 定價頁的舊版與新版文字。\n"
        "請用繁體中文回答：\n"
        "1. 是否有實質月費調價或免費額度變動？（若只是排版/行銷字眼微調請直接說『無實質調價』）\n"
        "2. 若有變動，寫一句 50 字內的摘要，可直接貼到 Threads 當避雷快訊。\n\n"
        f"【舊版】\n{old_text[:4000]}\n\n【新版】\n{new_text[:4000]}"
    )
    resp = requests.post(
        f"{base_url}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 300,
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"].strip()


def check_link_status(url: str) -> str:
    try:
        r = requests.head(url, headers=HEADERS, allow_redirects=True, timeout=15)
        if r.status_code in (403, 405):
            r = requests.get(url, headers=HEADERS, allow_redirects=True, timeout=15, stream=True)
        if r.status_code == 403:
            return "疑似防爬蟲 (403)"
        if r.status_code >= 400:
            return f"異常 ({r.status_code})"
        return "OK"
    except Exception as e:
        return f"失敗 ({type(e).__name__})"


def main():
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    tools = json.loads(TOOLS_PATH.read_text(encoding="utf-8"))
    today = date.today().isoformat()
    report_lines = [f"# AI 工具每週巡檢報告（{today}）", ""]
    changed = False

    for tool in tools:
        if tool.get("status") != "active":
            continue
        tid = tool["id"]
        link_status = check_link_status(tool["affiliate_url"])

        try:
            new_text, status = fetch_clean_text(tool["pricing_url"])
        except Exception as e:
            report_lines.append(f"- **{tool['name']}**：抓取失敗 ({e})｜連結：{link_status}")
            changed = True
            continue

        if status == "blocked_403" or new_text is None:
            report_lines.append(f"- **{tool['name']}**：官網開啟防爬蟲 (403)，建議人工月檢｜連結：{link_status}")
            continue

        new_hash = hashlib.sha256(new_text.encode("utf-8")).hexdigest()
        hash_file = SNAP_DIR / f"{tid}.sha256"
        text_file = SNAP_DIR / f"{tid}.txt"

        if hash_file.exists() and hash_file.read_text().strip() == new_hash:
            if link_status not in ("OK", "疑似防爬蟲 (403)"):
                report_lines.append(f"- **{tool['name']}**：定價頁無變動｜連結異常：{link_status}")
                changed = True
            continue

        if not hash_file.exists():
            hash_file.write_text(new_hash, encoding="utf-8")
            text_file.write_text(new_text, encoding="utf-8")
            report_lines.append(f"- **{tool['name']}**：已建立初始定價快照｜連結：{link_status}")
            changed = True
            continue

        old_text = text_file.read_text(encoding="utf-8") if text_file.exists() else ""
        summary = summarize_diff_with_llm(tool["name"], old_text, new_text)
        hash_file.write_text(new_hash, encoding="utf-8")
        text_file.write_text(new_text, encoding="utf-8")
        tool["last_verified_at"] = today
        report_lines.append(f"- **{tool['name']}**（連結：{link_status}）：\n  {summary}")
        changed = True

    if changed:
        TOOLS_PATH.write_text(json.dumps(tools, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        REPORT_PATH.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
        print("偵測到異動，已更新快照與報告。")
    else:
        print("本週無任何異動。")


if __name__ == "__main__":
    main()
