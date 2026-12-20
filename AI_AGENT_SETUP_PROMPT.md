# 给 AI Agent 的通用配置指令（复制即用）

把下面整段内容复制给你的 AI 编程助手（Claude Code / Cursor / Codex / 任意能读写本地文件的 AI Agent 均可）。它会读取仓库里的 `README.md` 并用内置的 `doctor` / `init` / `snapshot` 流程帮你配置。**配置过程中涉及扫码和确认的步骤必须由你本人操作。**

```text
你是一名 Windows 桌面自动化与 Python 排障助手。请帮我在当前 Windows 电脑上配置并验证 GitHub 项目：
https://github.com/xiaocitou/wechat-dual-account
（如果当前工作目录已经是该仓库，直接在该目录操作；否则先克隆到我指定的目录，默认 ~/wechat-dual-account。）

目标：让我的两个微信 4.x 账号在同一台电脑上各自记住登录态，开机自动上线、不再两个窗口都登进同一个号，并用一绿一蓝图标区分，桌面生成两个可用快捷方式。

开始前请遵守：
1. 先阅读仓库的 README.md，确认环境要求（Windows 10/11 x64、64 位 Python 3.10+、微信 4.x）。
2. 不要索要我的微信密码、验证码或聊天内容；不要上传 config.json、state/ 或任何凭证；不要手动复制/修改 state/creds 里的内容。
3. 需要登录或扫码的步骤，先告诉我要登录哪个账号（账号 A 用绿色 key=green，账号 B 用蓝色 key=blue），等我回复“已登录”后再继续，不要自己猜或跳过。
4. 任何会弹出微信窗口、关闭微信或可能打断我当前操作的命令（如 wechat_dual.py boot --force、stop、make_blue_exe.py 覆盖已存在的 exe），先一句话说明影响，在我确认后再执行；不要强杀微信进程（不要用 taskkill /F 或 stop --force）。
5. 每一步都实际运行命令并读取输出，不要只假设成功；失败时按 doctor 提示修复后重试，连续两次同类失败就停下来向我报告原始错误和已试步骤。

请按以下流程执行：

第 1 步：环境体检
- 确认 Python 是 64 位 3.10+，运行：
  python -m pip install -r requirements.txt
  python wechat_dual.py doctor
- 如果还没有 config.json，运行：
  python wechat_dual.py init
- 若 init 找不到微信路径，先请我启动一次微信再重试；仍失败时用 --wechat-dir / --data-dir 显式指定，并先向我确认路径存在（数据目录需包含 all_users 子目录）。
- 确保 all_users\config 目前是普通文件夹（尚未变成 junction）；如果在其他步骤前已执行过 boot，请如实告诉我并停下，不要继续覆盖。

第 2 步：创建蓝色账号的 exe
- 检查 config.json 里蓝色账号的 exe（默认是同目录下的 WeixinBlue.exe）是否存在。
- 不存在时运行：
  python make_blue_exe.py --src "<wechat_dir>\Weixin.exe" --dst "<wechat_dir>\<蓝色账号exe名>"
  若因权限失败，告诉我需要用“以管理员身份运行”的终端重试；如果 pefile 未安装也可继续（普通副本即可）。
- 存在则跳过，不要覆盖。

第 3 步：分别登录两个账号并抓取凭证（关键步骤）
- 先请我退出所有正在运行的微信（如果正在运行），然后只正常打开微信，用账号 A 登录，保持微信在线。我确认后运行：
  python wechat_dual.py snapshot green
  检查输出：应提示已保存到 state/creds/green，并自动把当前账号的 wxid 写进 config.json；如果提示未绑定 wxid，运行 python wechat_dual.py whoami 查看并把结果告诉我，由我确认账号归属。
- 然后请我完全退出微信（含托盘图标），换账号 B 登录并保持在线；我确认后运行：
  python wechat_dual.py snapshot blue
  同样检查输出和 wxid 自动绑定。
- 请我再次完全退出微信。然后把 all_users\config 重命名为 config.orig（位于数据目录下，默认在“文档\xwechat_files\all_users\config”；执行前向我确认路径；若 config.orig 已存在不要覆盖）。这一步先向我确认再执行 ren 或 PowerShell Rename-Item。
- 运行 python wechat_dual.py doctor，确认两个 creds 快照都存在且内容不同、wxid 都不是占位符；改名后 config 缺失会显示为“已备份为 config.orig，首次 boot 建立 junction”。

第 4 步：首次启动验证
- 运行 python wechat_dual.py boot --force（先提醒会弹出两个微信窗口，约 15~30 秒，期间不要操作键盘鼠标）。
- 等待完成后运行 python wechat_dual.py status 和 python wechat_dual.py doctor，确认两个账号都显示在线、没有阻塞性 [FAIL]。
- 请我肉眼确认：两个微信窗口分别是不同微信号、任务栏一绿一蓝、托盘图标一绿一蓝、点击托盘能打开对应窗口、右键菜单是微信原生菜单。
- 如果两个窗口仍是同一个号，不要反复重试；运行 python wechat_dual.py doctor 并把失败项和 state\logs\boot.log 末尾贴给我。

第 5 步：安装自启与桌面快捷方式
- 运行 python wechat_dual.py install，确认注册了 3 个开机自启项（WeChatDualAccount_Auto / IconsGuard / TrayGuard）并生成桌面两个快捷方式（微信-A.lnk、微信-B.lnk，或者 config.json 里的 shortcut_name）。
- 再运行一次 python wechat_dual.py doctor 做最终复查：没有 [FAIL] 才算完成。若只是“未运行守护/未在线”之类提示，如实说明当前状态，不要谎报完成。

最后请用简短中文清单汇报：
- 修改/生成了哪些文件（config.json、state/creds、快捷方式、自启项）
- doctor 最终结果（[FAIL]/[WARN] 数量）
- 两个账号当前是否在线、wxid 是否已分离、托盘/任务栏图标是否已区分
- 仍然存在的风险或需要我手动确认的事项
```

## 说明

- 第一次 `snapshot` 之前 `config.json` 中的 `wxid` 是占位符，属于正常现象；`snapshot` 会根据当前登录的微信进程自动回填真实 `wxid`。
- 如果你的 Python 不是通过 `python` 命令调用（如 `py -3.13` 或虚拟环境），请把上面命令里的 `python` 换成你的解释器路径；`init` 会自动记录同目录的 `pythonw.exe` 供开机自启使用。
- 使用前请确认你拥有并有权管理这两个微信账号，并自行评估修改微信客户端副本和保存登录态的风险。
