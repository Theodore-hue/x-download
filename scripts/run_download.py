# 逐条下载 run_links.txt 里的链接（给 GitHub Actions 用，纯标准库）。
# - 每条链接单独起一个 yt-dlp 进程，成功/失败都打印出来并汇总到 Actions 页面
# - --download-archive 让 yt-dlp 把成功的 id 记进 archive.txt（工作流会把它提交回仓库，下次自动跳过）
# - 有时间和体积预算：到点 / 到量就停，剩下的留给下一次
import argparse
import os
import re
import subprocess
import sys
import time

STATUS_RE = re.compile(r"/status(?:es)?/(\d+)")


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
        "--trim-filenames", "150",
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
        p = None
        try:
            p = subprocess.Popen(cmd)
            rc = p.wait(timeout=args.per_link_minutes * 60)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            rc = -9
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
            failed.append((url, rc))
            print("FAIL rc=%s (%ds)" % (rc, secs))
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
        summary.append("**失败链接（下次运行会自动再试）：**")
        summary.append("")
        for url, rc in failed[:30]:
            summary.append("- `%s`  (rc=%s)" % (url, rc))
        if len(failed) > 30:
            summary.append("- … 还有 %d 条" % (len(failed) - 30))
        summary.append("")
    write_summary(summary)


if __name__ == "__main__":
    main()