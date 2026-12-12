# PS5 Payloads Mirror

一份自维护的 PS5 payload 镜像索引，格式与
<https://itsplk.github.io/ps5-payloads-mirror/payloads_v2.json> 相同：
`payloads_v2.json`（顶层 `name` / `icons_url` / `payloads[]`）+ `icons.json`，
每个 payload 的 elf/bin 文件镜像到本仓库 tag 为 `payloads-mirror` 的 Release 里，
索引中的 `url` 指向该 Release 附件，`source_direct` 保留上游直链。

## 默认决策

用户未另行指定时按以下规则维护（要改就改 `config/payloads.json` 或脚本）：

- 收录范围：只收录自己监控项目中的 8 个：kstuff-ng、PS5 Syslang（简体中文版）、PS5Upload、ShadowMountPlus、nanoDNS、WebKit Autoloader、Payload Manager、Kraken Mount（Y2JB Autoloader 不收录，仍通过对话通知）。
- 版本选择：每个上游仓库取最新一个**非 prerelease、非 draft** 的 Release
  （按 GitHub 的 prerelease 标记判断，与版本号里带不带 beta 字样无关）。
- 图标：先复用原版的 `icons.json` 与各条目的 `icon_key`（原版没有图标的
  `lapy-jb-daemon` 保持没有）。公开分发前请留意图标的来源/授权，必要时换成自制的。
- 更新频率：GitHub Actions 每 6 小时跑一次，也可手动触发。
- 镜像 Release：tag 固定 `payloads-mirror`，每个 payload 只保留最新一版附件，
  更新时删除该 payload 的旧版附件。
- 失败处理：某个 payload 查不到/下载失败/附件选不准时保留它在索引里的旧条目，
  不中断整轮更新；全部失败时 workflow 报错。

一处与原版的差异：`pldmgr` 在原版索引里 `source` 写的是 `itsPLK/pldmgr`，
但 `source_direct` 实际来自 `itsPLK/ps5-payload-manager`。本仓库以
`source_direct` 的仓库为准，配置与生成的 `source` 都是
`itsPLK/ps5-payload-manager`。

## 仓库结构

```
payloads_v2.json            生成的索引（GitHub Pages 对外提供这个文件）
icons.json                  图标（base64 内嵌，icon_key 对应）
config/payloads.json        收录清单：id/name/repo/category/description/
                            icon_key/filename_template/asset_pattern/extract_file
scripts/update.py           更新脚本（纯标准库 Python 3.10+）
.github/workflows/update.yml  每 6 小时自动更新
dist/                       下载的镜像文件（本地生成，不提交，见 .gitignore）
```

`filename_template` 由原版 `filename` 与 `version` 推导，能复现现有文件名，
例如 `ps5upload_{version}.elf`、`etaHEN_{version}.bin`（etaHEN 是 .bin）、
`ShadowMountPlus_{version}.elf`（该版本无 v 前缀，模板不硬编码 v）。
个别条目的文件名前缀不等于 `name`（如 `Disk Space Analyzer` 的文件是
`ps5-disk-space-analyzer_{version}.elf`），模板里写死了正确前缀。

## 本地运行

```bash
# 只查版本、不下载不写文件
python3 scripts/update.py --dry-run --only ps5upload,kstuff-ng,shadowmountplus

# 真实更新全部（下载到 dist/，重写 payloads_v2.json）
python3 scripts/update.py

# 只更新某几个，其余条目原样保留
python3 scripts/update.py --only kstuff-ng
```

环境变量：

- `GITHUB_TOKEN`（可选）：带上后 GitHub API 限额从未认证的 60 次/小时
  （按出口 IP 算，很容易撞）涨到 5000 次/小时。token 只发给 api.github.com，
  不会写进任何文件。
- `MIRROR_BASE_URL`（可选）：拼索引里 `url` 的前缀，缺省是占位符
  `https://github.com/greatcgg/ps5-payloads-mirror/releases/download/payloads-mirror/`；
  workflow 里自动用本仓库名拼好。

脚本输出每条的状态（new / updated / unchanged / failed）和汇总；
非 dry-run 时还会在 `dist/update-summary.json` 写机器可读的变更摘要，
workflow 靠它删除被替代的旧附件。

附件选择规则：有 `asset_pattern` 时先按子串（不区分大小写）过滤；
有 `extract_file` 时选 zip 附件并从中解出该文件（如 ShadowMountPlus）；
否则在 .elf/.bin 附件里选。候选不恰好为 1 个时该条报错并保留旧数据，
这时给它在配置里补 `asset_pattern` 即可。

## 加新 payload

在 `config/payloads.json` 的 `payloads` 数组里加一条：

```json
{
  "id": "my-payload",
  "name": "MyPayload",
  "repo": "owner/repo",
  "category": "Utilities & Tools",
  "description": "One-line description",
  "icon_key": "可选；对应 icons.json 里 icons 的键，没有就省略",
  "filename_template": "MyPayload_{version}.elf",
  "asset_pattern": "可选；上游一个 Release 有多个 elf/bin 时用子串选文件",
  "extract_file": "可选；上游发 zip 时写要解出的文件名"
}
```

然后本地 `--dry-run --only my-payload` 验证能选对附件，再提交；
下一次 workflow 会自动镜像并写入索引。

## 首次部署

1. 在 GitHub 建一个**公开**仓库，把本目录推上去（`main` 分支）。
2. 仓库 Settings → Pages → Source 选 `main` 分支根目录 `/`。
   索引地址就是 `https://<用户名>.github.io/<仓库名>/payloads_v2.json`，
   `icons.json` 在同目录。
3. Actions 页手动跑一次 `Update payloads mirror` workflow
   （或等它每 6 小时自动跑）。它会：查 8 个上游、下载附件到 `dist/`、
   创建 `payloads-mirror` Release 并上传附件、删除旧版附件、
   把更新后的 `payloads_v2.json` 提交回 `main`。
4. 跑完确认 Release 里附件齐全、Pages 上的 JSON 里 `url` 已换成本仓库地址，
   再把 Pages 的 JSON 地址填到消费端（如 Payload Manager 的自定义源）。

注意：仓库里初始的 `payloads_v2.json` 是原版数据换了占位 `url`，
在首次 workflow 成功之前，镜像 Release 里还没有附件、链接是 404，
不要提前对外发布这个地址。

## 已知限制

- 上游若把新版只发成 prerelease，本镜像会停在上一个正式版，这是预期行为。
- 上游 Release 附件改名或新增变体导致选不准时，该条会停在旧版并在
  workflow 日志里报错，补 `asset_pattern` 后恢复。
- 镜像文件是上游 Release 附件的原样拷贝（zip 解包的除外），
  `checksum` 是镜像文件的 SHA256，消费端可据此校验。
