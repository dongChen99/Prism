# 东东全球自媒体矩阵管理平台 · 本机部署与第零阶段验证

2026 年 12 月 16 日，基于 [Laihiujin/Prism 04a2e178](https://github.com/Laihiujin/Prism/tree/04a2e178cbdf8e8a344fa068506e33e3dd7cb738)。保留上游历史和许可。本次只验证 macOS Apple Silicon 上的核心服务。账号、素材、运行数据和浏览器均不随仓库分发。

本机启动器支持验证模式和工作模式。两种模式都限制访问来源。后文中的未登录测试是首轮基线。真实账号信息与具体运营数据只保存在本机。

## 账号采集复测说明

- 抖音升级后首次采集会复核历史作品，后续仅更新近半年作品。若「仅自己可见」作品在创作者作品列表返回播放量 0，会保留原始返回值用于核对，页面标为「待核实」。保存过正值的显示历史读数。公开作品真实返回的 0 正常保留。播放均值与互动率均排除待核实的样本。
- 抖音长周期粉丝趋势和近 30 天播放、互动分开读取。小红书当前总粉丝取自创作者首页，经账号身份核对后写入。没有历史累计值时只保留每日涨跌，不从当前值倒推。账号日报的区间合计与作品累计值不能相互替代。
- 小红书按管理页笔记列表加载基础数据。笔记分析页使用近 180 天的发布时间范围，按笔记 ID 补充曝光量、封面点击率、平均观看时长及作品涨粉。可用范围取决于实际页面。请核对采集记录中的笔记总数和深度指标覆盖数，页面结构、权限或翻页条件变化都可能使结果不完整。
- 账号页手动检测 B 站会核对平台登录状态与绑定身份，自动轮询仍不包含 B 站。已发布视频列表为空时，单稿数据能力仍需有投稿的账号复测。
- 作品分析按平台、账号和作品 ID 区分同名作品。日报中没有上报的指标保留空值。验证时应同时核对有效指标、时间窗口、作品数、所属账号和重复采集后的行数。
- 公众号和视频号各自需要授权。本轮没有验证公开发布、创建草稿或预览推送。

## 在已安装的机器上使用

从仓库根目录运行以下命令。启动脚本只管理自己记录的进程，不接管占用相同端口的其他应用。电脑重启后需要再启动。

```bash
python3 scripts/phase0-local.py start
python3 scripts/phase0-local.py status
prism_backend/.venv/bin/python scripts/phase0-smoke.py
```

打开[账号管理](http://127.0.0.1:3000/account)、[视频发布](http://127.0.0.1:3000/publish/matrix)、[图文发布](http://127.0.0.1:3000/publish/note)、[创作者统计](http://127.0.0.1:3000/official-data)或[作品分析](http://127.0.0.1:3000/analytics)。停止服务使用 `python3 scripts/phase0-local.py stop`。日志在 `.phase0/`，工作区在 `runtime-data/data/`。这套配置没有启动 Hermes 模型、飞书推送、远程桌面或桌面安装包。

在[设置](http://127.0.0.1:3000/settings)的「运行概览」可切换本机运行模式。工作模式支持上传素材、保存发布预设、存草稿和提交发布任务。验证模式适用于账号登录、采集验证和已有预览操作。切换即时生效，重启后读取本机保存的模式。已提交的任务可在任务管理中查看或取消。

## 实测范围

| 项目 | 结果 |
| --- | --- |
| 服务恢复 | 本机完成一次五服务停止及重启。加固后重启对应进程并复测。Next.js 3000、FastAPI 7000、自动化服务 7001 和 Redis 6379 只监听 127.0.0.1。Celery 检测到 1 个在线工作节点 |
| 页面 | 账号、视频、图文、创作者数据和分析页面返回 HTTP 200。交互核对了添加账号的四个平台入口、图文可选范围和创作者中心导航 |
| 未登录测试 | 四站登录接口在初次部署时均返回非空二维码图像，随后已取消临时会话。未验证二维码是否可扫。加固后未重新生成二维码 |
| 预览和采集 | 5 个专用预览工具拒绝缺少账号的空请求。抖音视频仅读取 `preview` 参数定义。四站各 3 个查询接口正常，指定不存在账号的 4 个采集任务最终均报告无账号。没有把任务创建成功计作取数成功 |
| 数据离线测试 | 以模拟账号和规范化数据调用真实调度与入库路径。四站各两个同名账号可独立存储，重复采集、单账号失败隔离通过。作品表首次数值缺失时保留空值，通用分析表会记成 0 |
| 回归 | 260 项后端测试通过，另有 5 个子测试通过、56 条警告。新增 3 项模拟数据测试、5 项日志过滤测试独立通过。前端 TypeScript 检查通过。两项旧登录测试已适配异步身份同步和新的回调参数，未修改登录判定 |
| 依赖 | 前端原生产依赖审计记录 45 个受影响条目，其中 2 个为严重级别。升级后 npm 完整审计和生产审计均为 0。139 个已装 Python 包经 pip-audit 复查为 0，uv pip check 通过。仅对应本次依赖快照和当时公开的公告 |

| 平台 | 已确认 | 仍需实号验证 |
| --- | --- | --- |
| 抖音 | 视频入口存在。真实图文类配合模拟页面会在 `set_collection` 中断，进一步定位共缺 5 个扩展方法 | 登录保存、视频预览、图文修复后复测、后台作品 ID 与播放和涨粉 |
| 小红书 | 视频和图文都有预览与存草稿工具。工具目录比旧说明多了两种存稿入口 | 封面、图序、实际话题、曝光和收藏等指标。未做任何存稿 |
| 微信公众号 | 单独登录和创作者统计入口，图文工具只提供预览和草稿 | 图文排版、正式文章与阅读分享数据匹配，最终发表另行确认 |
| 微信视频号 | 视频发布和手机预览入口，图文页未列入视频号 | 账号选择、手机预览是否送达、实际作品回查、完播和平均播放时长 |

## 防护和边界

- 本机启动器限定监听地址。验证模式为 API 和自动化服务校验本机主机名和浏览器来源，限制写入范围，前端 API 代理也检查来源。已用隔离的测试应用验证拒绝非本机来源和发布操作。常规后端 CORS 使用配置的来源清单，参考 [FastAPI 的 CORS 说明](https://fastapi.tiangolo.com/tutorial/cors/)。
- 发布队列在 Redis 认领结果不确定、账号锁不可用或未取得有效凭证时停止。账号繁忙仍走原有退避。未验证执行中途锁续期失败时的全部行为。
- 启动器限制传入的环境变量、日志权限和运行目录权限。标准输出和错误流写盘前过滤常见敏感字段，验证模式关闭部分独立日志输出。过滤规则无法保证覆盖所有自由文本、历史文件或第三方日志。不要上传工作区、日志、二维码或数据库。参考 [OWASP 日志建议](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html)。
- 升级了 Next.js、React、LangChain 等依赖。该配置不使用 Camoufox，移除了引入 [orjson 公告涉及版本](https://osv.dev/vulnerability/PYSEC-2026-4404) 的可选依赖链。未验证 AI 模型调用。依赖复查只涵盖此处的 npm 锁文件和本机 Python 环境，其他安装方式、上游通用依赖表及 pnpm 锁文件未作同等验证。
- 本机服务依赖受信任的系统用户。回环访问和来源限制不能替代身份验证。Redis 未配置独立密码，本机其他进程可能访问。直接运行 CLI、使用其他启动方式或直接向队列发任务不享有相同的 HTTP 限制。当前仅适合受控的单机验证，未开展生产安全认证。

## 在另一台 Apple Silicon Mac 上复现

验证环境使用 Python 3.12、Node 22、npm 10、Redis 8 和 FFmpeg。需要 `uv`、`node`、`npm`、`redis-server` 和 `ffmpeg` 可用。当前机器的 Redis 位于 `.phase0/bin/`，脚本也支持 PATH 中的 Redis。启动器首次运行时会从示例生成缺失的采集配置，保留已有配置。本地验证用 npm。

```bash
umask 077
uv venv --python 3.12 prism_backend/.venv
uv pip install --python prism_backend/.venv/bin/python -r requirements-phase0-macos.txt
(cd prism_frontend && npm ci --legacy-peer-deps)
export PLAYWRIGHT_BROWSERS_PATH="$PWD/runtime-data/components/browsers/patchright/versions/current"
prism_backend/.venv/bin/python -m playwright install firefox
```

二维码登录还需要独立 Chromium 组件。可在受信任的 Mac 上将已安装的签名 Chrome 应用复制到项目目录，只复制应用程序，不复制个人浏览器配置。以下命令供首次准备使用。

```bash
app="/Applications/Google Chrome.app"
version=$(/usr/libexec/PlistBuddy -c 'Print CFBundleShortVersionString' "$app/Contents/Info.plist")
dest="runtime-data/components/browsers/google-chrome-macos/versions/$version"
mkdir -p "$dest"
test -d "$dest/Google Chrome.app" || cp -cR "$app" "$dest/"
codesign --verify --strict "$dest/Google Chrome.app" && printf '%s\n' '{"executableRelativePath":"Google Chrome.app/Contents/MacOS/Google Chrome"}' > "$dest/manifest.json"
```

独立副本应随浏览器更新重新核对。上游通用桌面打包流程不属于这套安装步骤。

## 复测命令

```bash
prism_backend/.venv/bin/python -I -B prism_backend/tests/test_phase_zero_creator_data.py -v
prism_backend/.venv/bin/python -I -B scripts/tests/test_phase0_redact.py -v
prism_backend/.venv/bin/python -I -B prism_backend/scripts/dev/diagnose_douyin_note_preview.py -v
(cd prism_frontend && node node_modules/typescript/bin/tsc --noEmit --incremental false)
(cd prism_frontend && npm audit)
```

第三条命令用于复现抖音图文的已知报错，返回成功表示找到了预期故障。后端回归请使用独立的临时数据目录和专用空 Redis 测试库。以下示例使用本机 Redis 的第 14 号库，锁测试会清理该库的测试锁。先确认该库没有业务数据。

```bash
(
  cd prism_backend || exit 1
  export PRISM_RUNTIME_DATA_DIR="$(mktemp -d)" PRISM_WORKSPACE=default
  export PRISM_DATA_DIR="$PRISM_RUNTIME_DATA_DIR/data" REDIS_URL=redis://127.0.0.1:6379/14
  mkdir -p "$PRISM_DATA_DIR/db"
  .venv/bin/python -B -m pytest -q tests/test_{note_presets_and_draft_preview,douyin_note_empty_params,douyin_content_validation,douyin_schedule_timezone,xiaohongshu_preview_guards,channels_creator_center,creator_center_errors,official_media_store,analytics_owner_transactions,wechat_mp_and_weibo_fixes,tencent_account_selection}.py \
    tests/test_{creator_publish_module,p0_publish_guards,publish_draft_guards,publish_path_guards,publish_reliability,publish_task_arguments,publish_unified_interface,publish_verification,publish_verification_transient,publishing_guard,login_result_delivery}.py \
    tests/test_runtime_lock{,_http,_real_redis}.py tests/test_douyin_login_identity.py \
    tests/test_publish_runtime_guard.py tests/test_phase0_boundary.py tests/test_creator_metrics_xhs.py tests/test_bili_account_status.py \
    tests/test_creator_readback.py tests/test_douyin_view_storage.py
)
```

## 实号测试顺序

授权后一次只接一个自有账号，先对照平台后台的历史作品。确认账号归属、作品 ID、统计口径和数据时间后，再使用批准的测试素材做单站预览。抖音图文修复前不进入正式发布。视频号手机预览可能产生真实推送。公众号草稿不等于公开文章。

可在平台仅有一个已绑定账号时使用 `prism_backend/.venv/bin/python scripts/phase0-smoke.py --collect douyin`，显式执行读取和本地入库。其余平台参数为 `xiaohongshu`、`bilibili`、`channels` 和 `wechat`。多账号时脚本会停止，避免默认采集所有账号。记录实际可用字段后再决定是否继续二开。
