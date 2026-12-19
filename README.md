# wechat-dual-account

Windows 微信 4.x 双账号**独立登录态 + 开机免扫码自启 + 绿/蓝图标区分 + 托盘点击直达**的实践方案。

> 仅用于自己合法拥有的账号之间的多开管理，不绕过微信的扫码、设备验证或任何安全机制。
> 修改客户端副本/登录态可能违反服务条款并有账号风险，请自行评估；与腾讯官方无关。

## 效果

- 两个桌面快捷方式（一绿一蓝），双击即可拉起两个账号；重复双击或并发启动不会互相杀掉实例。
- 开机自启，两个账号分别恢复各自登录态，只需自动点击一次「进入微信」，**无需每次重新扫码**（凭证过期/换设备仍需按微信流程重新验证）。
- 两个账号使用不同的 exe 与凭证快照，互不覆盖：
  - `Weixin.exe` → 账号 A（绿色图标 / 标题「微信-A（绿）」）
  - `WeixinBlue.exe` → 账号 B（蓝色图标 / 标题「微信-B（蓝）」）
- 任务栏窗口图标 + 通知区托盘图标均一绿一蓝；点击托盘对应图标直接唤回对应账号窗口。
- 自动点击使用后台 `PostMessage`，不移动鼠标、不抢前台焦点；带办公优先闸门（用户正在使用电脑时可选择等待或放弃）。
- 某个账号实例被关闭/不在线时，点击它的托盘图标会在后台自动补启动。

## 原理

```mermaid
flowchart LR
    S[桌面快捷方式 / 开机自启] --> L[全局互斥锁<br/>防并发双击]
    L --> B[boot]
    B --> J1[all_users/config<br/>目录联接 → creds/green]
    J1 --> P1[启动 Weixin.exe --multi]
    P1 --> J2[切到 creds/blue]
    J2 --> P2[启动 WeixinBlue.exe --multi]
    P1 --> C[后台 PostMessage 点进入微信]
    P2 --> C
    G1[wechat_icons_guard.py] --> T1[WM_SETICON / 标题区分任务栏图标]
    G2[wechat_tray_guard.py] --> T2[Shell_NotifyIcon 注册绿/蓝托盘图标<br/>隐藏微信自绘原图标]
```

| 问题 | 实测结论 |
|---|---|
| 微信 4.x 登录身份存在哪 | `xwechat_files/all_users/config/global_config` + `.crc`（唯一一份，决定登录界面/窗口显示哪个账号）；`all_users/login/<wxid>/key_info.db` 是聊天库密钥，不是登录凭证 |
| 如何固定两个账号 | 每个账号保存一份 `config` 快照到 `state/creds/<key>/`；启动前把 `all_users/config` 目录做成指向对应快照的 **junction**（目录联接，无需管理员） |
| 目录联接会不会被微信占用 | 微信运行中仍可 `os.rmdir` + `CreateJunction` 切换；进程启动后读取的是各自那份凭证 |
| 两张微信怎么区分（进程） | 复制 `Weixin.exe` 为 `WeixinBlue.exe` 同目录，按 exe 名绑定颜色/账号；可选把副本内绿色图标资源重着色为蓝色 |
| 任务栏窗口图标 | 跨进程 `WM_SETICON` 可生效；由 `wechat_icons_guard.py` 按 exe 名刷新 |
| 通知区托盘图标 | 微信 4.x 为自绘，改 exe 资源、`NIM_MODIFY`、替换 Explorer 图像列表都不可靠；最终改为守护程序隐藏原图标，自建 `Shell_NotifyIconW(NIM_ADD)` 图标 |
| 正常退出微信 | `WM_CLOSE` 只会隐藏到托盘；用 `WM_QUERYENDSESSION` + `WM_ENDSESSION` 让微信正常写盘退出，避免破坏登录态 |
| 自动点「进入微信」 | `uiautomation` 找到按钮后，直接用 `PostMessage(WM_MOUSEMOVE/WM_LBUTTONDOWN/WM_LBUTTONUP)` 发到登录窗客户区，不移动系统鼠标 |
| 隐藏到托盘的窗口 | 主窗会变成 `IsIconic=True`、坐标 `(-25600,-25600)`、尺寸 `159×27` 的特殊状态；用 `ShowWindow(SW_RESTORE)` 可唤回，且不能要求窗口“可见” |
| 双击快捷方式打不开 | 常见原因是快捷方式仍指向旧 Python 路径或旧工作目录；请用本仓库 `make_shortcuts.py` 生成 |
| 两个快捷方式同时启动 | 无锁时会互相把对方刚启动的进程当“残留”关闭；用全局互斥锁 + 单账号补启动解决 |

## 环境要求

- Windows 10/11 x64
- 微信 4.2.x（实测 4.2.1.11；其他 4.x 版本可先小规模验证）
- Python 3.10+ x64（建议 3.13），并安装依赖：

```powershell
python -m pip install -r requirements.txt
```

> `wechat_icons_guard.py` / `wechat_tray_guard.py` 由 `pythonw.exe` 后台运行。
> `make_shortcuts.py` 依赖 `pywin32` 的 `win32com`，请用 `python.exe` 运行。

## 快速开始

### 1. 准备目录与配置

```powershell
git clone <你的仓库地址> wechat-dual-account
cd wechat-dual-account
copy config.example.json config.json
python make_icons.py
```

编辑 `config.json`：

- `wechat_dir`：微信安装目录（`Weixin.exe` 所在目录），例如 `C:\Program Files\Tencent\Weixin`
- `data_dir`：微信数据目录，例如 `C:\Users\你的用户名\Documents\xwechat_files`
- `pythonw`：Python 的 `pythonw.exe` 完整路径（`where pythonw` 可查）
- `shortcut_dir`：桌面路径，例如 `C:\Users\你的用户名\Desktop`
- `accounts`：两个账号分别填：
  - `key`：自定义键（示例 `green` / `blue`）
  - `exe`：`Weixin.exe` 和 `WeixinBlue.exe`
  - `wxid`：你的微信内部 ID（在 `xwechat_files\wxid_*` 目录名里可以找到；用于把运行中进程映射回账号）
  - `title` / `tray_tip` / `icon` / `shortcut_name`：界面显示名、图标、快捷方式文件名
  - `uid`：托盘图标 ID，两个账号不能相同，默认 `1` / `2`

### 2. 准备蓝色 exe

复制 `Weixin.exe` 同目录为 `WeixinBlue.exe`（可选重着色图标资源）：

```powershell
python make_blue_exe.py --src "C:\Program Files\Tencent\Weixin\Weixin.exe" --dst "C:\Program Files\Tencent\Weixin\WeixinBlue.exe"
```

> 写入 Program Files 通常需要管理员权限；请只在可信本机操作。

### 3. 首次分别登录并保存两份凭证

1. 用微信正常登录 **账号 A**，保持在线；运行：

   ```powershell
   python wechat_dual.py snapshot green
   ```

2. 退出登录，正常登录 **账号 B**；运行：

   ```powershell
   python wechat_dual.py snapshot blue
   ```

3. 完全退出微信（含托盘图标），然后首次把原先的 `all_users\config` 目录改名备份：

   ```powershell
   ren "<data_dir>\all_users\config" config.orig
   ```

   > 这一步必须做且只需一次：脚本会把 `all_users\config` 变成指向 `state\creds\<key>` 的目录联接；
   > 如果原目录还在，脚本会拒绝覆盖并报错。`config.orig` 是你的原始备份。

4. 先手动启动验证一次：

   ```powershell
   python wechat_dual.py boot --force
   ```

   首次运行会创建 `all_users\config` junction，依次启动两个账号并自动点击进入；稍等 15~25 秒。

> 凭证快照过期或更换设备后，重新登录对应账号执行一次 `snapshot` 即可。
> 微信仍可能在安全策略要求时要求扫码/确认，本工具不绕过该流程。

### 4. 安装自启与快捷方式

```powershell
python install_autostart.py install
python make_shortcuts.py
```

- 自启项写入 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`：
  - `WeChatDualAccount_Auto`：`wechat_dual.py boot --login`
  - `WeChatDualAccount_IconsGuard`：`wechat_icons_guard.py run`
  - `WeChatDualAccount_TrayGuard`：`wechat_tray_guard.py run`
- 桌面生成两个 `.lnk`（一绿一蓝），目标为 `pythonw.exe`，参数为 `wechat_dual.py boot --force`。

## 常用命令

```powershell
python wechat_dual.py status          # 只读：账号进程、窗口、守护、暂停状态
python wechat_dual.py boot --force    # 立即启动/补齐两个账号（手动触发，不等空闲）
python wechat_dual.py start blue      # 只补启动指定账号，不动另一个
python wechat_dual.py stop            # 优雅关闭全部实例（保留登录态）
python wechat_dual.py enter           # 给可见登录窗点一次「进入微信」
python wechat_dual.py pause           # 暂停自动点击/自动启动
python wechat_dual.py resume          # 恢复
python install_autostart.py uninstall # 移除开机自启
```

## 办公优先（不打扰使用电脑）

- 除 `--force` / `--login` 外，普通 `boot` 会先检查键鼠空闲时间：空闲 ≥6 秒才执行；最多等 120 秒；持续占用则跳过本次，不弹窗。
- 自动点登录按钮只发后台窗口消息，不调用 `SetCursorPos` / `mouse_event` / `SendInput`。
- 托盘图标只有在**你主动点击**时才激活对应窗口；后台没有定时抢焦点逻辑。
- 需要临时完全停用：`python wechat_dual.py pause`，恢复用 `resume`。

## 常见问题与坑

- **点托盘图标没反应**
  1. 确认守护进程在跑：`python wechat_dual.py status`。
  2. 若对应账号进程不在线，点击图标会后台调用 `start <key>` 拉起；等 10~20 秒。
  3. 若进程在线但窗口停在 `159×27 @(-25600,-25600)`，守护会用 `SW_RESTORE` 唤回；仍无效可运行 `python wechat_dual.py start <key>` 或查看 `state\logs\tray_guard.log`。
- **快捷方式点了没反应**：重新运行 `python make_shortcuts.py`，确认目标 `pythonw.exe`、脚本路径均存在；不要把仓库放到移动硬盘/已卸载盘符。
- **两个账号变成同一个**：检查启动前 `all_users/config` junction 是否指向正确快照；重新执行 `snapshot` 并核对两个快照文件哈希不同。
- **托盘新图标没有未读红点**：新图标是守护程序自绘的状态入口，不等同于微信内部未读提示；可点图标打开真实微信窗口查看。
- **开机自启和手动双击同时发生**：全局互斥锁保证只跑一次，第二个进程会直接退出。
- **不要用无锁的多开器与本脚本混用**：多个启动器会争抢 `all_users/config` 和 exe 实例。

## 脱敏与安全说明

- 仓库不包含任何真实账号昵称、wxid、本机用户名、绝对路径、聊天数据或登录凭证。
- `config.json`、`state/`、`creds/`、日志与凭证快照都已在 `.gitignore` 中忽略；请勿把它们提交到公开仓库。
- 截图中若含账号信息，发布前请打码；仓库只包含通用图标与脚本。
- 凭证快照等同登录态，请妥善保管 `state/creds/`，不要上传网盘或发给他人。

## 许可证

MIT，详见 [LICENSE](LICENSE)。
