# 从 links.txt 里挑出还没归档的链接：按原始顺序、按 status id 去重，取前 N 条写到 run_links.txt。
# 用法: python scripts/pick_links.py --count 15 --out run_links.txt
import argparse
import os
import re

STATUS_RE = re.compile(r"/status(?:es)?/(\d+)")


def read_archive_ids(path):
    """archive.txt 每行形如:  twitter 2070931085324689408"""
    ids = set()
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    ids.add(parts[1].strip())
    return ids


def read_retry_counts(path):
    """retry_later.txt 每行: <sid>\t<失败次数>\t<原因>，失败次数 >= max_fail 的链接本次先跳过（暂缓）"""
    d = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                p = line.split("\t")
                if len(p) >= 2 and p[1].strip().isdigit():
                    d[p[0].strip()] = int(p[1].strip())
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--links", default="links.txt")
    ap.add_argument("--archive", default="archive.txt")
    ap.add_argument("--retry", default="retry_later.txt")
    ap.add_argument("--max-fail", type=int, default=2)
    ap.add_argument("--count", type=int, default=15)
    ap.add_argument("--out", default="run_links.txt")
    args = ap.parse_args()

    done = read_archive_ids(args.archive)
    retry = read_retry_counts(args.retry)
    fresh = []        # 从没失败过的链接（优先挑）
    retrying = []     # 失败过 1 次的链接（等新的挑完了再回头试）
    seen = set()
    pending = 0
    quarantined = 0

    with open(args.links, encoding="utf-8", errors="ignore") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            m = STATUS_RE.search(line)
            sid = m.group(1) if m else None
            if sid:
                if sid in seen or sid in done:
                    continue
                seen.add(sid)
                if retry.get(sid, 0) >= args.max_fail:
                    quarantined += 1
                    continue
            pending += 1
            if sid and retry.get(sid, 0) > 0:
                retrying.append(line)
            else:
                fresh.append(line)

    picked = (fresh + retrying)[: max(0, args.count)]
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(picked) + ("\n" if picked else ""))

    msg = "待下载 %d 条（已去重、已排除已归档），本次挑选 %d 条" % (pending, len(picked))
    if quarantined:
        msg += "；另有 %d 条多次失败已暂缓（见 retry_later.txt）" % quarantined
    print(msg)

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("### 本次挑选\n\n- %s\n\n" % msg)


if __name__ == "__main__":
    main()