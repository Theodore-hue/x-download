# X 视频批量下载（GitHub Actions 版）

不用 VPN：GitHub 的服务器在海外，能直接访问 X。在网页上点一下 Run workflow，它就会按 `links.txt` 的顺序把视频下好，打包成 zip 让你下载。

## 文件说明

| 文件 | 作用 |
| --- | --- |
| `links.txt` | 待下载链接（947 行，去重后 921 条，都还没下过） |
| `archive.txt` | 已下载记录（yt-dlp 写入，工作流会自动提交更新） |
| `scripts/pick_links.py` | 挑出本次要下的 N 条（跳过 archive 里已有的） |
| `scripts/run_download.py` | 逐条调用 yt-dlp 下载，到时间/体积上限就停 |
| `.github/workflows/x-download.yml` | 工作流本体 |
| `secret_X_COOKIES_B64.txt` | **不是给仓库的**：`cookies.txt` 的 base64，内容要填进 GitHub Secret（已在 .gitignore 里，不会被提交） |

## 一次性配置（5 步）

1. **新建仓库**：github.com → 右上角 `+` → New repository → 名字如 `x-download` → 选 **Public** → 不要勾 Add README → Create repository。
   （选 Public 的原因：公开仓库 Actions 分钟数无限；私有仓库免费版每月只有 2000 分钟。）
2. **把本文件夹推上去**（PowerShell）：
   ```powershell
   cd G:\下载X\github
   git init
   git add .
   git commit -m "init"
   git branch -M main
   git remote add origin https://github.com/<你的用户名>/x-download.git
   git push -u origin main
   ```
   第一次 push 会弹出浏览器登录 GitHub 授权。
3. **配 Secret**：仓库页 → Settings → Secrets and variables → Actions → New repository secret
   - Name：`X_COOKIES_B64`
   - Secret：打开 `secret_X_COOKIES_B64.txt`，把里面那一整行（2192 个字符，不要带空格换行）粘进去 → Add secret
4. **开写权限**：Settings → Actions → General → Workflow permissions → 选 **Read and write permissions** → Save
   （不开的话 `archive.txt` 提交不回去，每一轮都会从同一条重新开始）
5. **开跑**：仓库页 → Actions → 左侧选「X 视频批量下载」→ Run workflow
   - `count`：本次最多下几条（默认 15）
   - `max_gb`：本次下载总体积上限，GB（默认 1；到量就停）
   → Run workflow

## 跑完怎么拿文件

- 运行结束后，在同一次运行页面最下方的 **Artifacts** 里点 `x-videos-N` 下载 zip → 解压到 `G:\新的下载`
  （目录结构与电脑版一致：`昵称 @ID/标题_id.mp4`，合并好的 mp4）
- 运行页面的 Summary 会显示成功/失败条数、失败链接列表（失败的下次会自动再试）
- `archive.txt` 会自动提交回仓库，下一次 Run 自动接着下后面的链接，不用改任何文件
- 下完建议在 Actions 页面把该 artifact 删掉：GitHub 免费账户的 Actions 存储额度只有 500 MB，超了按量计费（$0.25/GB·月）；`retention-days` 设了 2 天，忘了删也会自动过期

## 注意事项

- 单次运行最长 6 小时（GitHub 限制）；脚本设了 310 分钟时间预算 + 体积预算，到点 / 到量就停，剩下的下回继续。
- cookies 过期或被 X 要求验证时（日志里会看到 403 / 要求 cookies），重新导出 `cookies.txt`，再用 PowerShell 生成 base64 更新 Secret：
  `[Convert]::ToBase64String([IO.File]::ReadAllBytes('G:\下载X\cookies.txt'))`
- 公开仓库的 Actions 日志任何人可看（里面只有链接和文件名；cookies 走 Secret，不会出现在日志里）。