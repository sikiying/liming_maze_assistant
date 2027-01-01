# 自动黎明界 · 迷宫助手

面向《公主连结！Re:Dive》黎明界玩法的 Windows 桌面工具。它通过 ADB 连接 Android 模拟器，结合页面识别与迷宫进度数据，辅助规划路线、选择角色和编队。战斗结束后，可以在本地分析 EX 与 Boss 的通关阵容。

本目录为 **V5.1.8 源码版**。你可以单独运行阵容分析工具，也可以连接模拟器使用助手。多开管理器按设备保存设置，每个助手进程独立运行。

## 可以做什么

| 场景 | 功能 |
| --- | --- |
| 准备开局 | 设置公会、初始角色、路线条件与保留票数 |
| 探索迷宫 | 识别当前页面，跟踪区域与格子进度，按策略处理事件和遗物，按勾选的商品类型和接口实际售价购买 |
| 战斗编队 | 按角色权重、职业、属性与关卡预设选队，核对已选角色，处理失败换队 |
| 管理多台设备 | 绑定 ADB 设备，分别启动、暂停或停止任务，查看每个实例的状态 |
| 复盘通关记录 | 按关卡、属性、伤害类型筛选本地记录，比较阵容出现频率与耗时，导出 CSV 和编队预设 |

## 从源码启动

建议使用带 Tcl/Tk 的 64 位 Python 3.11。在项目根目录打开 PowerShell，执行以下命令。

```powershell
py -3.11 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements.txt
& $py .\desktop_entry.py
```

无参数启动会打开多开账户管理器。使用同一个 PowerShell 窗口，还可以按需运行以下入口。

| 入口 | 命令 |
| --- | --- |
| 单设备助手 | `& $py .\liming_maze_assistant.py --serial emulator-5554` |
| 本地阵容分析 | `& $py .\battle_analysis_app.py` |
| 本机记录与更新服务 | `& $py .\server\battle_records_server.py --host 127.0.0.1 --no-auto-import` |

单设备命令中的 `emulator-5554` 是示例。请先启用模拟器的 ADB 调试，将 Android SDK Platform-Tools 加入 `PATH`，或将 `adb.exe` 及配套 DLL 放到 [adb/](adb/)，再用 `adb devices` 或 `.\adb\adb.exe devices` 查看实际序列号。只使用本地分析工具时可跳过这一步。

### 首次使用

1. 在管理器里新建配置，选择已授权的设备。点击“打开助手”检查参数，准备好后再启动任务。
2. 未安装 Lanly109 运行时时，请确认当前设备显示“决策：内置”。全新的单窗口初始配置使用内置决策，多开管理器的新配置可能默认选中 Lanly109。
3. 在角色权重页调整优先级，在预设队伍页设置 EX 和 Boss 对策。源码版附带 312 个角色、91 件遗物、23 组关卡映射和 11 套示例队伍。角色初始权重统一为 50。
4. 如需查看历史战斗，打开本地阵容分析，导入自己的 JSONL、数据库或记录目录。通关样本中的出场频率不能直接当作胜率。

## 配套资源与本地设置

- **设备与网络**　自动操作使用 ADB。读取迷宫接口进度的功能可能需要在模拟器上配置代理与证书。仅在自己管理并获准使用的设备上启用。停止使用后可在管理器中清理代理。
- **可选模型**　[Lanly109 集成说明](LANLY_DECISION_README.md)介绍了模型与关卡范围。使用模型时需在 `integrations/lanly109/` 补齐 v1.1 配套的 `labyrinth_server.exe`、运行库及两个 ONNX 模型。文件校验值见[版本清单](integrations/lanly109/UPSTREAM_VERSION.json)。
- **可选服务端**　更新、预设同步及分析工具的默认服务地址已改为 `http://127.0.0.1:15565`。上表中的命令仅监听本机。使用其他部署方式前请检查监听地址和访问控制，详见[服务端说明](server/README.md)。
- **直连参数**　源码不附带登录签名和资源密钥。需要以下功能时，在启动进程前通过本机环境变量提供有权使用的参数。离线分析与查看界面无需填写。

| 环境变量 | 用途 |
| --- | --- |
| `LIMING_BILI_SDK_SIGN_SECRET` | B 服 SDK 登录签名 |
| `LIMING_BILI_RES_KEY` | B 服资源请求、国服主数据库下载 |
| `LIMING_CHANNEL_RES_KEY` | 渠道服资源请求 |
| `LIMING_UO_APP_KEY` | 华为与 4399 渠道授权交换 |

## 数据与隐私

助手默认将个人数据保存在 Windows“文档”下的 `LmjAutoManage`，可通过 `LIMING_MAZE_USER_DATA_DIR` 指定其他位置。启动时可能从旧安装目录迁移设置。若在原电脑看见已有账号，请先检查用户数据目录。阵容分析工具和服务端还会分别使用项目下的 `data/` 和 `server/data/`。

公开目录中的 `config/` 是初始配置。请在仓库外保存自己的账号、凭据、证书和运行数据。提交修改前检查 `git diff --cached`，尤其留意已经被 Git 跟踪的配置文件。`.gitignore` 无法过滤已跟踪文件中的新增内容。

## 开发与测试

| 路径 | 内容 |
| --- | --- |
| [desktop_entry.py](desktop_entry.py)、[multi_instance.py](multi_instance.py) | 启动分发、多开管理与设备隔离 |
| [liming_maze_assistant.py](liming_maze_assistant.py)、`labyrinth_*.py` | 桌面界面、识别、迷宫进度与战斗流程 |
| `native_*.py`、`lanly_*.py` | 登录及开局流程、可选编队决策服务 |
| [config/](config/)、[assets/](assets/)、[unit/](unit/) | 初始配置、识别模板和角色头像 |
| [server/](server/)、[database/](database/) | 记录与更新服务、游戏数据库下载工具 |
| [tests/](tests/) | 单元测试、离线协议及界面回归测试 |

以下测试使用本地样例，不需要登录游戏或连接模拟器。

```powershell
& $py -m unittest tests.test_account_tickets tests.test_battle_analysis_catalog tests.test_guild_initial_roles tests.test_shop_api_pricing
```

部分回归测试依赖原始实机截图、历史版本包、`.build_tcl/` 或外部模型，这些资源未随源码提供。`build/` 和 `.build_tmp/` 仅保留校验、模板生成脚本和参考清单。V5.1.8 的打包校验需要本地已有的 V5.1.7 完整包及验证记录。构建完整客户端还需另备 PyInstaller、ADB、模型运行时及对应上游源码包。

更多说明见[多开管理](MULTI_ACCOUNT_README.md)、[阵容分析](BATTLE_ANALYSIS_README.md)和[版本更新](UPDATE_README.md)。其中涉及 EXE 和随包资源的步骤适用于完整客户端。

## 第三方说明

协议与流程参考来源见[第三方声明](THIRD_PARTY_NOTICES_NATIVE.txt)。Lanly109 组件的[许可证](integrations/lanly109/LICENSE)与[依赖声明](integrations/lanly109/THIRD_PARTY_NOTICES.txt)单独保留。游戏名称、角色图标和其他第三方素材的权利归各自权利人所有。
