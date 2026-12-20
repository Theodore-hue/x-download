# 逐条下载 run_links.txt 里的链接（给 GitHub Actions 用，纯标准库）。
# - 每条链接单独起一个 yt-dlp 进程，成功/失败都打印出来并汇总到 Actions 页面
# - --download-archive 让 yt-dlp 把成功的 id 记进 archive.txt（工作流会把它提交回仓库，下次自动跳过）
# - 有时间和体积预算：到点 / 到量就停，剩下的留给下一次
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

STATUS_RE = re.compile(r"/status(?:es)?/(\d+)")

# ---- X GraphQL 复核（与本地 GUI 的 _probe_tweet 一致）：区分「真·没视频」和「X 限流返回空结果」 ----
TW_GRAPHQL = "https://x.com/i/api/graphql/2ICDjqPd81tulZcYrtpTuQ/TweetResultByRestId"
TW_AUTH = ("AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D"
           "1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA")
TW_FEATURES = {
    "creator_subscriptions_tweet_preview_api_enabled": True,
    "tweetypie_unmention_optimization_enabled": True,
    "responsive_web_edit_tweet_api_enabled": True,
    "graphql_is_translatable_rweb_tweet_is_translatable_enabled": True,
    "view_counts_everywhere_api_enabled": True,
    "longform_notetweets_consumption_enabled": True,
    "responsive_web_twitter_article_tweet_consumption_enabled": False,
    "tweet_awards_web_tipping_enabled": False,
    "freedom_of_speech_not_reach_fetch_enabled": True,
    "standardized_nudges_misinfo": True,
    "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
    "longform_notetweets_rich_text_read_enabled": True,
    "longform_notetweets_inline_media_enabled": True,
    "responsive_web_graphql_exclude_directive_enabled": True,
    "verified_phone_label_enabled": False,
    "responsive_web_media_download_video_enabled": False,
    "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
    "responsive_web_graphql_timeline_navigation_enabled": True,
    "responsive_web_enhance_cards_enabled": False,
}


def read_cookie_jar(cookies_path):
    jar = {}
    try:
        with open(cookies_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                p = line.split("\t")
                if len(p) >= 7:
                    jar[p[5]] = p[6]
    except OSError:
        pass
    return jar


def probe_tweet(sid, cookies_path):
    """返回 (state, detail)：video=数据里有视频 | nomedia=确实只有图/文 | gone=已删/不可用 | unknown=拿不到结论"""
    jar = read_cookie_jar(cookies_path)
    if not jar.get("auth_token") or not jar.get("ct0"):
        return "unknown", "cookies 缺 auth_token/ct0"
    q = {
        "variables": json.dumps({"tweetId": sid, "withCommunity": False,
                                 "includePromotedContent": False, "withVoice": False}, separators=(",", ":")),
        "features": json.dumps(TW_FEATURES, separators=(",", ":")),
        "fieldToggles": json.dumps({"withArticleRichContentState": False}, separators=(",", ":")),
    }
    url = TW_GRAPHQL + "?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + TW_AUTH,
        "x-csrf-token": jar.get("ct0", ""),
        "x-twitter-auth-type": "OAuth2Session",
        "x-twitter-client-language": "en",
        "x-twitter-active-user": "yes",
        "Cookie": "; ".join("%s=%s" % (k, v) for k, v in jar.items()),
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        "Accept": "*/*",
    })
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:  # noqa: BLE001
        return "unknown", "GraphQL 请求失败: %s" % e
    result = ((data.get("data") or {}).get("tweetResult") or {}).get("result") or {}
    if not isinstance(result, dict) or not result:
        return "unknown", "GraphQL 返回空 tweetResult"
    if "tombstone" in result:
        return "gone", "tombstone"
    if result.get("__typename") == "TweetUnavailable":
        return "gone", "TweetUnavailable"
    tw = result.get("tweet") if isinstance(result.get("tweet"), dict) else result
    legacy = tw.get("legacy") or {}
    media = ((legacy.get("extended_entities") or {}).get("media")) or []
    kinds = [m.get("type") for m in media if isinstance(m, dict)]
    if "video" in kinds or "animated_gif" in kinds:
        return "video", ",".join(str(k) for k in kinds)
    quoted = ((tw.get("quoted_status_result") or {}).get("result") or {})
    if quoted:
        qleg = quoted.get("legacy") or {}
        qk = [m.get("type") for m in ((qleg.get("extended_entities") or {}).get("media") or [])
              if isinstance(m, dict)]
        if "video" in qk or "animated_gif" in qk:
            return "video", "quoted"
    return "nomedia", ",".join(str(k) for k in kinds)


def bump_retry(path, sid, reason):
    """把失败次数记到 retry_later.txt；同一链接失败 >= 2 次后 pick_links 会先暂缓它，避免每轮都占名额。"""
    rows = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8", errors="ignore") as f:
                for line in f:
                    p = line.rstrip("\n").split("\t")
                    if p and p[0].strip():
                        cnt = int(p[1]) if len(p) > 1 and p[1].strip().isdigit() else 0
                        rows[p[0].strip()] = [cnt, p[2] if len(p) > 2 else ""]
        except OSError:
            pass
    cur = rows.get(sid, [0, ""])
    cur[0] += 1
    cur[1] = reason
    rows[sid] = cur
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for k in sorted(rows, key=lambda x: -rows[x][0]):
            f.write("%s\t%d\t%s\n" % (k, rows[k][0], rows[k][1]))


def classify_fail(text):
    t = (text or "").lower()
    if "unsupported url" in t:
        return "unsupported"
    if "no video could be found" in t or "no video" in t:
        return "novideo"
    if "file name too long" in t or "errno 36" in t:
        return "toolong"
    if "timed out" in t or "timeout" in t or "http error 5" in t or "connection" in t or "eof" in t:
        return "network"
    return "unknown"


def run_ytdlp(cmd, timeout_s):
    """跑 yt-dlp，边跑边把 stderr 打回日志，返回 (rc, stderr 末尾文本)。"""
    p = subprocess.Popen(cmd, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1)
    tail = []

    def reader():
        try:
            for line in p.stderr:
                tail.append(line.rstrip("\n"))
                try:
                    sys.stderr.write(line)
                    sys.stderr.flush()
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    try:
        rc = p.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        rc = -9
    th.join(3)
    return rc, "\n".join(tail[-80:])


def archive_has(archive_path, sid):
    try:
        with open(archive_path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                p = line.split()
                if len(p) >= 2 and p[1].strip() == sid:
                    return True
    except OSError:
        pass
    return False


def archive_add(archive_path, sid):
    """yt-dlp 记进 archive 的 id 有时不等于链接里的 status id（引推/转推的视频），把链接自己的 id 也补记上，防止下次重复挑到同一条。"""
    with open(archive_path, "a", encoding="utf-8", newline="\n") as f:
        f.write("twitter %s\n" % sid)


def human_size(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return "%.1f %s" % (n, unit)
        n /= 1024.0
    return "%.1f TB" % n


def dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def write_summary(lines):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", default="run_links.txt")
    ap.add_argument("--archive", default="archive.txt")
    ap.add_argument("--retry", default="retry_later.txt")
    ap.add_argument("--out", default="downloads")
    ap.add_argument("--cookies", default="cookies.txt")
    ap.add_argument("--budget-minutes", type=float, default=300.0)
    ap.add_argument("--max-gb", type=float, default=1.0)
    ap.add_argument("--per-link-minutes", type=float, default=30.0)
    ap.add_argument("--sleep", type=float, default=2.0)
    args = ap.parse_args()

    if not os.path.isfile(args.cookies) or os.path.getsize(args.cookies) < 50:
        print("ERROR: 没有可用的 cookies.txt（Secret 没配好？）")
        sys.exit(1)
    if not os.path.isfile(args.list):
        print("ERROR: 找不到 %s" % args.list)
        sys.exit(1)

    with open(args.list, encoding="utf-8", errors="ignore") as f:
        links = [ln.strip() for ln in f if ln.strip()]

    if not links:
        print("run_links.txt 是空的：没有待下载的链接（可能全都下完了）")
        write_summary(["### 没有待下载的链接", "", "links.txt 里的链接都已归档，或本次 count=0。"])
        return

    os.makedirs(args.out, exist_ok=True)
    start = time.time()
    budget = args.budget_minutes * 60.0
    max_bytes = args.max_gb * 1024 ** 3

    # 参数与本机下载器 (download_x_gui.py 的 _download) 保持一致
    base = [
        "yt-dlp",
        "--cookies", args.cookies,
        "--impersonate", "chrome",
        "--no-colors",
        "--newline",
        "--retries", "5",
        "--fragment-retries", "5",
        "--socket-timeout", "30",
        "--windows-filenames",
        "--trim-filenames", "50",
        "--sleep-requests", "1",
        "--download-archive", args.archive,
        "--merge-output-format", "mp4",
        "--paths", "home:" + args.out,
        "-o", "%(uploader)s @%(uploader_id)s/%(title)s_%(id)s.%(ext)s",
    ]

    ok, failed, left = [], [], []

    for i, url in enumerate(links, 1):
        if time.time() - start > budget:
            left = links[i - 1:]
            print("到时间预算了，剩 %d 条留给下一次" % len(left))
            break
        if dir_size(args.out) >= max_bytes:
            left = links[i - 1:]
            print("到体积上限（%.1f GB），剩 %d 条留给下一次" % (args.max_gb, len(left)))
            break

        t0 = time.time()
        before = dir_size(args.out)
        print("\n===== [%d/%d] %s =====" % (i, len(links), url), flush=True)
        cmd = base + [url]
        rc, err_text = run_ytdlp(cmd, args.per_link_minutes * 60)
        if rc == -9:
            print("单条超时 %d 分钟，已终止" % args.per_link_minutes)
        secs = int(time.time() - t0)
        grow = dir_size(args.out) - before

        if rc == 0:
            ok.append(url)
            m = STATUS_RE.search(url)
            if m and not archive_has(args.archive, m.group(1)):
                archive_add(args.archive, m.group(1))
            print("OK (%ds, +%s)" % (secs, human_size(grow)))
        else:
            kind = classify_fail(err_text)
            m = STATUS_RE.search(url)
            sid = m.group(1) if m else None
            note = ""
            if kind == "unsupported" and sid:
                # 链接跳到了站外/根本不是推文，永远不会成功：直接记进 archive 跳过
                if not archive_has(args.archive, sid):
                    archive_add(args.archive, sid)
                note = " → 已标记跳过（不是可下载的推文）"
            elif kind == "novideo" and sid:
                state, detail = probe_tweet(sid, args.cookies)
                if state in ("nomedia", "gone"):
                    if not archive_has(args.archive, sid):
                        archive_add(args.archive, sid)
                    kind = "nomedia"
                    note = " → GraphQL 复核：%s（%s），确实没有视频，已跳过" % (state, detail)
                else:
                    bump_retry(args.retry, sid, "novideo:" + state)
                    if state == "video":
                        kind = "novideo-hasvideo"
                        note = " → GraphQL 复核发现其实有视频（%s），不是永久，已记入 retry_later.txt 下次再试" % detail
                    else:
                        note = " → 复核无结论（%s），已记入 retry_later.txt" % detail
            elif sid:
                bump_retry(args.retry, sid, kind)
                note = " → kind=%s，已记入 retry_later.txt" % kind
            failed.append((url, rc, kind))
            print("FAIL rc=%s (%ds) kind=%s%s" % (rc, secs, kind, note))
        time.sleep(args.sleep)

    used = time.time() - start
    total_size = dir_size(args.out)
    print("\n===== 本次汇总 =====")
    print("成功 %d，失败 %d，留给下次 %d，用时 %.1f 分钟，共 %s"
          % (len(ok), len(failed), len(left), used / 60.0, human_size(total_size)))

    summary = [
        "### 本次下载结果", "",
        "- 成功：**%d** 条" % len(ok),
        "- 失败：**%d** 条" % len(failed),
        "- 留给下次：**%d** 条" % len(left),
        "- 用时：%.1f 分钟，体积 %s" % (used / 60.0, human_size(total_size)),
        "",
    ]
    if failed:
        summary.append("**失败链接（多次失败的会暂缓，见 retry_later.txt）：**")
        summary.append("")
        for url, rc, kind in failed[:30]:
            summary.append("- `%s`  (rc=%s, %s)" % (url, rc, kind))
        if len(failed) > 30:
            summary.append("- … 还有 %d 条" % (len(failed) - 30))
        summary.append("")
    write_summary(summary)


if __name__ == "__main__":
    main()