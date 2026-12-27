import os
import re
import json
import html
import hashlib
import datetime
from playwright.sync_api import sync_playwright

SCHEDULE_FILE = "schedule.json"
HK_TZ = datetime.timezone(datetime.timedelta(hours=8))

KNOWN_MEMBERS = ["Marf", "Gao", "Day", "Candy", "Winka", "Ivy", "Sumling", "All"]
MEMBER_ALIASES = {
    "marf": "Marf", "邱彥筒": "Marf",
    "gao": "Gao", "沈貞巧": "Gao",
    "day": "Day", "許軼": "Day",
    "candy": "Candy", "王家晴": "Candy",
    "winka": "Winka", "陳泳伽": "Winka",
    "ivy": "Ivy", "蘇雅琳": "Ivy",
    "sumling": "Sumling", "芯駖": "Sumling", "李芯駖": "Sumling",
    "all": "All", "全員": "All", "collar": "All",
}


def load_existing_data():
    if os.path.exists(SCHEDULE_FILE):
        try:
            with open(SCHEDULE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def fetch_latest_collar_post():
    """使用 Playwright 讀取連登音樂台最新 COLLAR 討論區及置頂/頭樓內容"""
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            locale="zh-HK",
            timezone_id="Asia/Hong_Kong",
            viewport={"width": 1280, "height": 800},
        )
        page = context.new_page()

        # 1. 前往連登音樂台
        print("正在前往連登音樂台...")
        page.goto("https://lihkg.com/category/21", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(5000)

        # 2. 取得音樂台最新帖子列表
        cat_data = page.evaluate("""async () => {
            const res = await fetch('https://lihkg.com/api_v2/thread/category?cat_id=21&page=1&count=60');
            if (!res.ok) return { error: res.status };
            return await res.json();
        }""")

        if not cat_data or cat_data.get("error") or cat_data.get("success") != 1:
            browser.close()
            raise RuntimeError(f"無法讀取音樂台列表（可能被 Cloudflare 阻擋）：{cat_data}")

        # 3. 尋找期數最大的《COLLAR討論區》帖子
        items = cat_data.get("response", {}).get("items", [])
        candidates = []
        for item in items:
            title = item.get("title", "")
            m = re.search(r"COLLAR\s*討論區\s*[\(（](\d+)[\)）]", title, re.IGNORECASE)
            if m:
                candidates.append((int(m.group(1)), item))

        if not candidates:
            browser.close()
            raise RuntimeError("在音樂台第 1 頁找不到《COLLAR討論區》帖子。")

        candidates.sort(key=lambda x: x[0], reverse=True)
        latest_issue, latest_thread = candidates[0]
        thread_id = latest_thread["thread_id"]
        thread_title = latest_thread["title"]
        thread_url = f"https://lihkg.com/thread/{thread_id}/page/1"
        print(f"找到最新帖子：({latest_issue}) {thread_title} -> {thread_url}")

        # 4. 直接打開帖子網頁，攔截連登前端自帶驗證標頭的 API 回應
        thread_data = None
        try:
            with page.expect_response(
                lambda r: r.request.method == "GET"
                and f"/api_v2/thread/{thread_id}/page/1" in r.url
                and r.status == 200,
                timeout=30000,
            ) as resp_info:
                page.goto(thread_url, wait_until="domcontentloaded", timeout=45000)
            thread_data = resp_info.value.json()
        except Exception as e:
            print(f"攔截 API 回應失敗，改用網頁文字備援：{e}")

        # 備援：若 API 攔截不到或失敗，直接讀取已渲染的網頁樓層文字
        fallback_text = ""
        if not thread_data or thread_data.get("success") != 1:
            page.wait_for_timeout(4000)
            fallback_text = page.evaluate("""() => {
                const posts = Array.from(document.querySelectorAll('div[data-post-id]'));
                return posts.length > 0 ? posts[0].innerText : '';
            }""")

        browser.close()

        if thread_data and thread_data.get("success") == 1:
            resp = thread_data.get("response", {})
            pinned = resp.get("pinned_post")
            first_post = resp.get("item_data", [{}])[0]

            raw_html = (
                pinned.get("msg", "")
                if pinned and len(pinned.get("msg", "")) > 80
                else first_post.get("msg", "")
            )
            text = re.sub(r"<br\s*/?>", "\n", raw_html, flags=re.IGNORECASE)
            text = re.sub(r"</(p|div|li)>", "\n", text, flags=re.IGNORECASE)
            text = re.sub(r"<[^>]+>", "", text)
            text = html.unescape(text).strip()
        elif fallback_text.strip():
            text = fallback_text.strip()
        else:
            raise RuntimeError(f"無法讀取帖子內容：{thread_data}")

        return {
            "issue": latest_issue,
            "thread_title": thread_title,
            "thread_url": thread_url,
            "raw_text": text,
        }


def infer_year(month, today):
    """根據目前香港日期自動推算跨年年份"""
    if month < today.month - 6:
        return today.year + 1
    if month > today.month + 6:
        return today.year - 1
    return today.year


def add_two_hours(time_str):
    h, m = map(int, time_str.split(":"))
    total = min(h * 60 + m + 120, 23 * 60 + 59)
    return f"{total // 60:02d}:{total % 60:02d}"


def extract_members(text, fallback=None):
    found = []
    # 優先掃描括號內的成員名單
    for group in re.findall(r"[\(（]([^\)）]+)[\)）]", text):
        tokens = re.split(r"[\s,&/、+]+", group.strip())
        for tok in tokens:
            mapped = MEMBER_ALIASES.get(tok.lower())
            if mapped and mapped not in found:
                found.append(mapped)

    # 若括號內無成員，掃描整行關鍵字
    if not found:
        for key, val in MEMBER_ALIASES.items():
            if re.search(rf"(?<![a-zA-Z]){re.escape(key)}(?![a-zA-Z])", text, re.IGNORECASE):
                if val not in found:
                    found.append(val)

    if not found and fallback:
        return list(fallback)
    return found if found else ["All"]


def split_member_bracket(text):
    """將文字依成員括號切成 (標題, 地點/尾段, 成員清單)"""
    for m in re.finditer(r"[\(（]([^\)）]+)[\)）]", text):
        tokens = re.split(r"[\s,&/、+]+", m.group(1).strip())
        matched = [MEMBER_ALIASES[t.lower()] for t in tokens if t.lower() in MEMBER_ALIASES]
        if matched:
            dedup = list(dict.fromkeys(matched))
            before = text[:m.start()].strip()
            after = text[m.end():].strip()
            return before, after, dedup
    return text.strip(), "", []


def clean_flags_and_notes(text):
    """抽出 非公開/FC場/重播/映前 等標記，回傳清理後的字串與標籤"""
    is_private = bool(re.search(r"非公開|FC場|閉門", text, re.IGNORECASE))
    is_replay = bool(re.search(r"重播", text))
    notes = []

    if re.search(r"FC場", text, re.IGNORECASE):
        notes.append("FC場")
    for tag in re.findall(r"[\(（](映前|映後|待定|TBC)[\)）]", text, re.IGNORECASE):
        notes.append(tag)

    cleaned = re.sub(r"[\(（](?:映前|映後|待定|TBC)[\)）]", "", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bFC場\b|非公開|重播", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -–—")
    return cleaned, is_private, is_replay, notes


def extract_time(text):
    """解析行首時間（支援 15:00、14:15/14:30、21:30(?)）"""
    m = re.match(
        r"^(\d{1,2}:\d{2})(?:/(\d{1,2}:\d{2}))?\s*(\(\?\)|（\?）)?\s*(.*)$",
        text.strip(),
    )
    if not m:
        return "", "", [], text.strip()

    t1, t2, uncertain, rest = m.group(1), m.group(2), m.group(3), m.group(4).strip()
    h, mn = map(int, t1.split(":"))
    start_time = f"{h:02d}:{mn:02d}"
    end_time = add_two_hours(start_time)

    extra_notes = []
    if t2:
        extra_notes.append(f"場次時間 {t1}/{t2}")
    if uncertain:
        extra_notes.append("時間待定")
    return start_time, end_time, extra_notes, rest


def parse_lihkg_text(raw_text):
    """純 Python 規則解析連登《COLLAR討論區》置頂帖行程"""
    today = datetime.datetime.now(HK_TZ).date()
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]

    events = []
    ongoing = []
    coming_soon = []

    section = "schedule"  # schedule | soon | later
    current_date = None
    group_title = ""
    group_members = []

    for idx, line in enumerate(lines):
        # 略過來源網址或分隔線
        if re.match(r"^(source\s*:|https?://|[-=—_]{3,})", line, re.IGNORECASE):
            continue

        # 偵測區塊標題
        if re.match(r"^coming\s+but\s+not\s+soon\s*:?$", line, re.IGNORECASE):
            section = "later"
            continue
        if re.match(r"^coming\s+soon\s*:?$", line, re.IGNORECASE):
            section = "soon"
            continue

        # Coming Soon / Coming but not soon 區塊
        if section in ("soon", "later"):
            members = extract_members(line)
            title, after, matched = split_member_bracket(line)
            if not matched:
                title, after = line, ""
            coming_soon.append({
                "title": title,
                "members": members,
                "note": after,
                "tier": section,
            })
            continue

        # 常駐 / 上映中項目（以 + 開頭）
        if line.startswith("+"):
            body = line[1:].strip()
            members = extract_members(body)
            title, after, matched = split_member_bracket(body)
            if not matched:
                title, after = body, ""
            ongoing.append({
                "title": title,
                "members": members,
                "note": after,
            })
            continue

        # 日期行（例如 27/12、1/1、28/12 12:30 ...、25/1- 21:30(?) ...）
        dm = re.match(r"^(\d{1,2})/(\d{1,2})(-)?\s*(.*)$", line)
        if dm:
            day_num, month_num = int(dm.group(1)), int(dm.group(2))
            has_dash = bool(dm.group(3))
            rest = dm.group(4).strip()

            if not (1 <= month_num <= 12 and 1 <= day_num <= 31):
                continue

            year = infer_year(month_num, today)
            try:
                current_date = datetime.date(year, month_num, day_num).isoformat()
            except ValueError:
                continue

            group_title = ""
            group_members = []

            # 純日期標題（下一行是子項目）
            if not rest:
                continue

            start_time, end_time, time_notes, after_time = extract_time(rest)
            next_is_sub = (
                idx + 1 < len(lines)
                and re.match(r"^[-•*]\s*", lines[idx + 1]) is not None
            )

            # 例如「27/12《憤怒鳥大電影3》見面場 (Day)」後面接著多個 -場次
            if not start_time and next_is_sub:
                t_part, _, m_list = split_member_bracket(rest)
                group_title = t_part
                group_members = m_list if m_list else extract_members(rest)
                continue

            # 單行完整行程（有時間或全天紀念日）
            title_raw, loc_raw, m_list = split_member_bracket(after_time)
            members = m_list if m_list else extract_members(after_time)
            loc_clean, priv_l, rep_l, notes_l = clean_flags_and_notes(loc_raw)
            title_clean, priv_t, rep_t, notes_t = clean_flags_and_notes(title_raw)

            notes = time_notes + notes_t + notes_l
            if has_dash:
                notes.insert(0, "起")

            events.append({
                "title": title_clean or after_time,
                "date": current_date,
                "start_time": start_time,
                "end_time": end_time,
                "all_day": not bool(start_time),
                "location": loc_clean,
                "members": members,
                "is_private": priv_l or priv_t,
                "is_replay": rep_l or rep_t,
                "notes": " · ".join(dict.fromkeys(notes)),
            })
            continue

        # 子項目（以 - / • / * 開頭，承接上一個日期或群組標題）
        if re.match(r"^[-•*]\s*", line) and current_date:
            body = re.sub(r"^[-•*]\s*", "", line).strip()
            start_time, end_time, time_notes, after_time = extract_time(body)

            if group_title:
                # 承接群組標題（如見面場各場次）
                loc_clean, is_priv, is_rep, extra_n = clean_flags_and_notes(after_time)
                notes = time_notes + extra_n
                events.append({
                    "title": group_title,
                    "date": current_date,
                    "start_time": start_time,
                    "end_time": end_time,
                    "all_day": not bool(start_time),
                    "location": loc_clean,
                    "members": extract_members(after_time, fallback=group_members),
                    "is_private": is_priv,
                    "is_replay": is_rep,
                    "notes": " · ".join(dict.fromkeys(notes)),
                })
            else:
                # 同一日期下的獨立活動
                title_raw, loc_raw, m_list = split_member_bracket(after_time)
                members = m_list if m_list else extract_members(after_time)
                loc_clean, priv_l, rep_l, notes_l = clean_flags_and_notes(loc_raw)
                title_clean, priv_t, rep_t, notes_t = clean_flags_and_notes(title_raw)
                notes = time_notes + notes_t + notes_l

                events.append({
                    "title": title_clean or after_time,
                    "date": current_date,
                    "start_time": start_time,
                    "end_time": end_time,
                    "all_day": not bool(start_time),
                    "location": loc_clean,
                    "members": members,
                    "is_private": priv_l or priv_t,
                    "is_replay": rep_l or rep_t,
                    "notes": " · ".join(dict.fromkeys(notes)),
                })

    return {
        "events": events,
        "ongoing": ongoing,
        "coming_soon": coming_soon,
    }


def main():
    existing = load_existing_data()

    try:
        post = fetch_latest_collar_post()
    except Exception as e:
        print(f"[警告] 本次抓取略過，保留舊有 schedule.json。原因：{e}")
        return

    content_hash = hashlib.sha256(post["raw_text"].encode("utf-8")).hexdigest()
    if existing.get("source_hash") == content_hash:
        print("置頂帖內容與上次完全相同，無需更新。")
        return

    print("偵測到新行程內容，正在使用內建規則解析...")
    parsed = parse_lihkg_text(post["raw_text"])

    if not parsed["events"]:
        print("[警告] 解析結果為 0 筆行程（可能置頂帖格式異常），保留舊有 schedule.json。")
        return

    output = {
        "updated_at": datetime.datetime.now(HK_TZ).isoformat(),
        "issue": post["issue"],
        "thread_title": post["thread_title"],
        "thread_url": post["thread_url"],
        "source_hash": content_hash,
        "events": parsed["events"],
        "ongoing": parsed["ongoing"],
        "coming_soon": parsed["coming_soon"],
    }

    with open(SCHEDULE_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(
        f"更新完成！寫入 {len(output['events'])} 個日期行程、"
        f"{len(output['ongoing'])} 個常駐項目、{len(output['coming_soon'])} 個即將推出項目。"
    )


if __name__ == "__main__":
    main()
