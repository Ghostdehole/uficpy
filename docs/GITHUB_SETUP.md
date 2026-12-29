# 构建与发布

`Build and Release` 负责测试、编译和发布，使用仓库自带的 `GITHUB_TOKEN`，需要 `contents: write` 权限。PR 使用只读权限，运行同一套核心同步检查、测试和预览打包，不发布 Release。

## 触发方式

- 推送 `main`：使用最新稳定版 scrcpy 构建。
- 手动运行：`scrcpy_version` 可填 `latest`、`locked` 或具体版本号。
- 定时任务：每天 UTC 03:23 检查上游；应用版本、核心版本和提交没有变化时跳过发布。上游新版有待审阅的源码变化时，Actions 会给出警告，在运行摘要中列出版本和文件名，保留当前 Release，不打包、不发布。

同步脚本会核对官方版本、协议源码、JAR 的 SHA-256 和归档内容。临时故障时，每个地址最多尝试 3 次。源码站持续返回 503 等临时 HTTP 错误时，脚本会改用 GitHub Contents API，版本、路径和预期摘要不变。下载最终失败、已锁定版本的摘要变化或 JAR 校验不通过，定时任务也会报错。

PR、推送、手动构建和本地同步遇到同样的源码变化时仍会报错（`requires protocol/options review`）。先对比日志列出的文件，检查连接顺序、帧格式、控制消息和启动参数，必要时适配后端并补测试。确认兼容后更新 `scripts/core-contract.json`，执行 `python3 scripts/sync_core.py --version latest`，把生成的 `scrcpy-server.jar`、`core-lock.json` 和 `version.txt` 一起提交。旧版完整校验记录按版本保存在 `previous_versions`，可用具体版本号复现；新版本不能混用不同版本的文件摘要。

## 版本与附件

`VERSION` 是 uficpy 版本；`version.txt` 和 `core-lock.json` 记录 scrcpy 版本。Release 标签包含应用版本、核心版本和工作流运行编号，每次构建使用独立标签。

| 附件 | 内容 |
| --- | --- |
| `uficpy-arm64.tar.gz` | Android ARM64 运行包 |
| `uficpy-armv7.tar.gz` | Android ARMv7 运行包（32 位，GOARM=7） |
| `uficpy_plugin-v<版本>.js` | UFI-TOOLS 插件，例如 `uficpy_plugin-v2.2.3.js` |
| `uficpy-mirror.zip` | 两种架构的后端镜像目录，供静态下载站同步 |
| `uficpy-source.zip` | 本次构建的源码和核心文件 |
| `release.json` | 固定标签、两种架构运行包与插件的大小及 SHA-256 |
| `repo.json` | 指向本次插件附件的商店源 |
| `core-lock.json` | scrcpy 版本及官方资产摘要 |
| `SHA256SUMS` | 附件校验表 |

源码中的插件文件名保持 `uficpy_plugin.js`。仓库根目录的 `repo.json` 跟随主分支，Release 附件中的 `repo.json` 指向固定标签下带版本号的插件。

所有附件先上传到草稿，上传完成后再公开并设为 latest。失败留下的草稿不会被自动安装使用；重跑生成新标签。

## 本地打包

`sh build.sh` 运行测试、编译后端并生成发布文件。测试环境和命令见 [测试说明](VALIDATION.md)。本地打包默认使用 `-local` 标签。

Fork 的发布清单使用 `GITHUB_REPOSITORY`。插件默认发布源为 `Ghostdehole/uficpy`，可在“管理与诊断 → 高级设置 → 发布源”中修改。备用下载源和同步目录见 [备用下载源](MIRROR.md)。
