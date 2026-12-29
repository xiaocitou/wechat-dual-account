# 微信双开不串号：两个微信号各自记住登录，开机自动上线，一绿一蓝一眼分清

> 给 Windows 上需要同时用两个微信号的人：不用虚拟机、不用每次重启重新扫码，两个号各自保留登录态，开机后各自回到自己的聊天窗口。

你有没有经历过这种崩溃：桌面上明明有两个微信快捷方式，点开却都登进了同一个号；关掉重来、再扫一次码，好不容易两个都上了线，第二天开机又回到原点——登录框还是同一个账号，另一个号又被挤掉、又得找手机扫码。

**这个项目解决的就是这一件事：让两个微信号在同一台 Windows 电脑上“各记各的登录态”，不再互相覆盖。** 顺带把两个号的图标做成一眼能分清的一绿一蓝，关机再开也能自动上线。

## 适合谁

- 一个工作号 + 一个生活号，或两个业务号都要挂在一台 Windows 电脑上的人。
- 不想装安卓模拟器、不想开虚拟机、不想每次登录都去找手机扫码的人。
- 愿意用本地脚本自己动手（或让 AI 助手帮忙配置）的人，不需要服务器、不上传数据。

## 你会得到什么

- **两个快速入口**：桌面生成 `微信-A（绿）`、`微信-B（蓝）` 两个快捷方式，双击拉起对应账号；连点或并发启动也不会互相把对方关掉。
- **不再串号**：两个账号各自保存一份凭证快照，启动前自动切到自己的那份，开机后两个窗口各登各的号。
- **开机自动上线**：注册开机自启，登录 Windows 后自动依次恢复两个账号并点掉「进入微信」，不用打开手机重新扫码（正常关机/重启不影响；**异常关机、断电、死机、换设备或触发微信安全验证**时，微信服务端会话可能失效，仍需按微信流程重新扫码一次，详见[常见问题](#常见问题与坑)）。
- **明显区分**：
  - 任务栏窗口图标 + 标题：一个绿、一个蓝。
  - 托盘原生图标：绿色号保持微信原生绿图标，蓝色号在原位置改成蓝色；**左键/右键菜单/悬停提示都是微信原生行为**。
- **不抢鼠标**：自动点击用后台窗口消息，不移动系统鼠标；开机自启只在登录时跑，日常手动启动带办公优先等待闸门（可用 `pause` 临时停用）。
- **一句话维护**：`doctor` 体检、`status` 看状态、`stop` 优雅退出、`uninstall` 一键撤掉自启和快捷方式。

## 它是怎么做到的（30 秒版）

```mermaid
flowchart LR
    S[快捷方式 / 开机自启] --> L[全局互斥锁]
    L --> B[boot]
    B --> J1[all_users/config<br/>junction → creds/green]
    J1 --> P1[启动 Weixin.exe --multi]
    P1 --> J2[切换 junction → creds/blue]
    J2 --> P2[启动 WeixinBlue.exe --multi]
    P1 --> C[后台 PostMessage 点“进入微信”]
    P2 --> C
    G1[wechat_icons_guard.py] --> T1[任务栏/标题一绿一蓝]
    G2[wechat_tray_guard.py] --> T2[绿号保留原生托盘图标<br/>蓝号在 Explorer 图标表原位换蓝图标]
```

微信 4.x 把「登录身份」放在同一份 `xwechat_files\all_users\config\global_config`（配 `.crc`）里，两份快捷方式共用它，所以必然一起登录同一个号。本项目的做法很朴素：

1. 给每个账号保存一份完整的 `all_users/config` 目录快照（`state/creds/green`、`state/creds/blue`）。
2. 启动谁，就把 `all_users/config` 这个目录做成指向谁快照的**目录联接（junction）**。目录联接不需要管理员权限，微信运行中也能切换。
3. 两个账号用不同的 exe（`Weixin.exe` / `WeixinBlue.exe`）顺序拉起并自动点一次「进入微信」；两个进程读到的是各自快照里的登录身份，于是各登各的号。

## 快速开始

**环境**：Windows 10/11 x64、64 位 Python 3.10+、微信 4.2.x 桌面版（实测 4.2.1.11；其他 4.x 建议先小规模验证）。

```powershell
git clone https://github.com/xiaocitou/wechat-dual-account.git
cd wechat-dual-account
python -m pip install -r requirements.txt
python wechat_dual.py init        # 自动探测微信安装/数据目录、桌面、pythonw，生成 config.json 和图标
```

> 如果 `init` 找不到路径：先启动一次微信再重试，或用 `python wechat_dual.py init --wechat-dir "..." --data-dir "..."` 显式指定。`config.json` 里的 `wxid` 暂时是占位符，下一步登录后 `snapshot` 会自动写回真实 `wxid`。

```powershell
# 1) 登录「绿色」账号 A（此时 all_users/config 还是普通文件夹）
python wechat_dual.py snapshot green

# 2) 完全退出/切换账号，登录「蓝色」账号 B
python wechat_dual.py snapshot blue

# 3) 完全退出微信（含托盘图标），把原配置目录改名备份（只需一次）
ren "%USERPROFILE%\Documents\xwechat_files\all_users\config" config.orig
#    ↑ data_dir 不在默认位置时请改成自己的路径；doctor 会提醒还差这一步

# 4) 创建蓝色账号的 exe 副本（和 Weixin.exe 同目录）
python make_blue_exe.py --src "C:\Program Files\Tencent\Weixin\Weixin.exe" --dst "C:\Program Files\Tencent\Weixin\WeixinBlue.exe"

# 5) 首次启动验证 + 安装开机自启和桌面快捷方式
python wechat_dual.py boot --force
python wechat_dual.py doctor
python wechat_dual.py install
```

- 第 4 步写入 `Program Files` 通常需要管理员权限；先关掉微信并用管理员终端运行。没装 `pefile` 时会生成普通副本，不影响区分效果（图标由守护进程着色）。
- `boot --force` 会依次弹出两个微信登录窗并自动点「进入微信」，大约需要 15~30 秒；首次诊断建议在你不忙的时候运行。
- 两个账号都上线后，`doctor` 应显示没有 `[FAIL]`；再执行 `install`，以后双击桌面快捷方式或下次登录 Windows 即可。

> **首次 `snapshot` 必须在 `all_users/config` 还是普通文件夹时分别完成**；一旦 `boot` 把它变成 junction，每个账号的登录更新会直接写进各自快照，不需要再次 `snapshot`。凭证过期时，运行 `python wechat_dual.py start blue`（或先 `stop` 再 `boot --force`）让对应账号重新走一次微信登录即可。

## 把配置交给你的 AI Agent

不想自己敲命令？把 [`AI_AGENT_SETUP_PROMPT.md`](AI_AGENT_SETUP_PROMPT.md) 里的整段提示词复制给你的 AI 编程助手，它会按仓库里的 `doctor` / `init` / `snapshot` 流程自动探测、配置并逐步向你确认需要扫码的步骤。

## 常用命令

| 命令 | 作用 |
|---|---|
| `python wechat_dual.py doctor` | 只读体检：依赖、路径、凭证是否相同、wxid、自启、快捷方式、当前在线状态 |
| `python wechat_dual.py init` | 自动探测环境并生成 `config.json` 与图标（已有配置不覆盖，`--force` 才覆盖） |
| `python wechat_dual.py snapshot green` | 把当前登录的配置目录整目录快照到 `state/creds/green`，并自动写入当前账号 `wxid` |
| `python wechat_dual.py boot --force` | 立即按顺序启动/补齐两个账号（手动触发，不等空闲） |
| `python wechat_dual.py start blue` | 只启动/补齐指定账号，不动另一个（凭证过期重扫也用它） |
| `python wechat_dual.py stop` | 优雅关闭全部微信进程并写盘；默认不强杀，`stop --force` 才会强杀 |
| `python wechat_dual.py status` | 查看在线 pid、窗口、守护进程、暂停状态 |
| `python wechat_dual.py whoami` | 查看当前已登录微信进程对应的 `wxid`（排查串号用） |
| `python wechat_dual.py pause` / `resume` | 临时停用 / 恢复自动点击与普通启动闸门 |
| `python wechat_dual.py install` / `uninstall` | 安装/移除开机自启与桌面快捷方式 |

## 不同环境的适配点

- **自动探测**：安装目录读注册表 `HKCU/HKLM\Software\Tencent\Weixin\InstallPath`、运行中进程和常见目录；数据目录优先从微信进程打开的文件定位 `xwechat_files`，其次 `文档` / OneDrive 文档；桌面用系统 Known Folder 解析（OneDrive 重定向也能找到）。
- **高 DPI 缩放**：窗口大小判断按窗口 DPI 折算成 96 DPI 逻辑尺寸，125%/150%/200% 缩放下不会把登录窗误判成主窗。
- **微信小版本差异**：窗口类名按 `Qt…QWindowIcon` / `mmui::*` 前缀匹配，托盘窗口类按 `Qt…TrayIconMessageWindow*` 匹配，不写死 Qt 版本号；不同小版本仍建议先跑一次 `doctor` 和 `boot --force` 验证。
- **自定义盘符/便携安装**：`wechat_dir`、`data_dir`、`pythonw`、`shortcut_dir` 都可在 `config.json` 里写绝对路径；`pythonw` 留空会自动找当前 Python 同目录或 PATH 里的 `pythonw.exe`。
- **无需管理员**：切换凭证用目录联接（junction），只有创建 `WeixinBlue.exe` 写入 `Program Files` 时才需要管理员。
- **每个 Windows 用户单独配置**：项目按当前用户目录和 HKCU 自启工作；同一台电脑的多个 Windows 用户请各自执行一遍 init/快照。
- **不想用托盘着色**：把 `config.json` 里蓝色账号的 `tray_icon` 删掉即可（守护不再向 Explorer 发送远程调用），任务栏图标和窗口标题仍会一绿一蓝；适合对安全软件较敏感的环境。

## 常见问题与坑

| 现象 | 原因 / 解决 |
|---|---|
| 开机后两个窗口还是同一个号 | 两个快照的 `global_config` 相同或其中一个没生成。跑 `doctor`，它会直接报「两个凭证快照内容相同」；分别正常登录两个不同账号各 `snapshot` 一次 |
| 快捷方式点了没反应 | 多半是快捷方式还指向旧的 Python 路径或旧仓库位置。重新 `python wechat_dual.py install`；或先跑 `python wechat_dual.py doctor` 看自启/快捷方式检查 |
| 点托盘图标没反应 / 右键菜单不对 | 本方案保留微信原生托盘图标，左键和右键都走微信自身逻辑。若之前装过旧版替身图标脚本，先结束旧守护，再运行 `python wechat_tray_guard.py once`；日志 `state\logs\tray_guard.log` 出现 `recolor blue ... result=2` 即成功 |
| 蓝色托盘图标偶尔变回绿色 | 微信或 Explorer 刷新图标会重画，守护约每 6 秒复查并重新上色；确认守护在跑（`doctor`） |
| 两个快捷方式同时点 / 连点 | 启动互斥锁保证只执行一次，不会再把对方刚启动的进程当残留关掉 |
| 关机或 `stop` 后凭证损坏/丢登录 | 默认绝不强杀，靠 `WM_QUERYENDSESSION` / `WM_ENDSESSION` 让微信自己落盘；只有显式 `stop --force` 才强杀 |
| 自动点「进入微信」没点到 | 确认已安装 `uiautomation`；`doctor` 会检查依赖。不要用管理员权限运行脚本去点非管理员的微信（Windows UIPI 会拦截消息） |
| 高 DPI 缩放后点错窗口 | 已按 DPI 逻辑尺寸分类；仍异常可运行 `status` 看窗口的 `logical=` 尺寸 |
| 换电脑或凭证过期 | `start <key>` 拉起对应账号按微信流程重新扫码即可；junction 机制下新登录态会直接写回 `state/creds/<key>` |
| 微信自动升级后只剩一个账号上线、蓝色窗口消失 | 微信升级会替换 `Weixin.exe`，旧版 `WeixinBlue.exe` 会被新版挤掉。`boot` 启动前会自动比对两个 exe 的版本并重新复制蓝色副本；也可手动运行 `python make_blue_exe.py --src ... --dst ...` 同步。日志出现 `blue exe synced: 4.2.1.11 -> 4.2.2.14` 即生效 |
| 开机后两个窗口都停在二维码页（网络慢/Wi‑Fi 刚开机） | 自动启动现在会先等能连上微信服务器再拉起微信；如果仍遇到（例如启动后断网又恢复），`boot` 会在网络就绪后重试一次。日志出现 `waiting for network before launching WeChat ...` → `network ready after Ns` 即生效 |
| 上次是正常关机，这次开机却还要扫码 | 先确认上次是否真的正常关机：断电、死机、长按电源、强制重启会让 Windows 记录「上次关闭是意外的」，微信服务端判定会话失效，**本地任何文件备份都救不回来**，只能重扫一次。重扫后 `%APPDATA%\Tencent\xwechat\login\<wxid>\key_info.dat` 与 `all_users\login\<wxid>\key_info.db*` 会自动更新（不用重新 `snapshot`），此后正常关机即可继续免扫码。日志出现 `auto_enter TIMEOUT ... logins=N` 时也会给出这条 HINT |

> 已知边界：本项目只面向「在同一台电脑上拥有/管理的两个微信账号」，不绕过微信的扫码、设备验证或风控；修改客户端副本（`WeixinBlue.exe`）和登录态可能违反微信服务条款并带来账号风险，请自行评估；与腾讯官方无关。微信 4.x 升级后若目录结构或窗口类名变化，可能需要更新脚本；`doctor` 会帮你先定位哪一环断了。

## 脱敏与安全

- 仓库不包含任何真实昵称、`wxid`、用户名、本机绝对路径、聊天数据或登录凭证。
- `config.json`、`state/`（含 `state/creds/` 登录态快照）、日志已写入 `.gitignore`，请勿提交到公开仓库，也不要把 `creds` 发给他人。
- 自动点登录和托盘着色都在本机完成，不联网、不上传任何数据；托盘着色会向 Explorer 注入本进程代码，若杀毒软件拦截，删除 `tray_icon` 配置即可降级为只改任务栏图标/标题。

## 许可证

MIT，详见 [LICENSE](LICENSE)。
