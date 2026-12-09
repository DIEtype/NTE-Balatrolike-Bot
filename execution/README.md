# Anomaly执行插件

Anomaly负责加载插件、提供宿主服务和管理生命周期。本项目在此基础上实现训练器入口与手牌采集。 [Anomaly平台仓库](https://github.com/AnomalyNTE/Anomaly) · [Anomaly插件开发文档](https://github.com/AnomalyNTE/Anomaly/blob/main/docs/developer-guide/plugin-development.md)

| 入口 | 职责 |
| --- | --- |
| [训练器插件](trainer/launcher.cpp) | 在Anomaly中打开桌面程序，把当前宿主与会话目录关联起来 |
| [采集与执行插件](collector/collector.cpp) | 读取当前牌局，提交绑定到该局面和版本的动作，保存回执 |
| [策略转译](trainer/policy_bridge.py) | 读取观测，调用v108，校验合法动作，观察请求的后态 |
| [桌面程序](trainer/trainer_gui.py) | 显示当前策略、局面、执行状态与桌宠 |

定向客流、翻新和拆除由采集插件直接调用游戏的 `RequestUseEmpowerCardWithRequestID`，提交前用 `CanUseEmpowerCardOnBuilding` 预检，不再依赖 CityPaver。CityPaver 0.3.36 及以上仅在旧版采集插件时作为回退，且不随本项目分发。其他功能按宿主提供的服务运行。 [采集插件清单](collector/manifest.json) · [CityPaver来源与许可](../THIRD_PARTY.md#citypaver)

## 构建

在仓库根目录运行。原生插件需要Anomaly SDK和Windows x64 MSVC Build Tools。输入包含`Anomaly`、`SDK`和`Tools`的Anomaly安装根目录。

```powershell
$AnomalyRoot = Read-Host 'Anomaly 安装根目录'
.\build.ps1 -AnomalyRoot $AnomalyRoot
.\install.ps1 -AnomalyRoot $AnomalyRoot
```

插件安装到`Anomaly/plugins`。桌面运行时和训练记录通常位于Anomaly安装根目录下的`Research/NTE-Balatrolike-Bot`。插件源安装无法识别该根目录或无法写入时，两个插件共用`%LOCALAPPDATA%/NTE-Balatrolike-Bot`。

## 分发

编译插件后，在装好`requirements.txt`的Windows x64 Python 3.13环境中运行以下命令。

```powershell
python pack-runtime.py
python execution/pack-catalog.py
```

`pack-runtime.py`生成Windows整合包。`pack-catalog.py`从同一整合包生成两个Anomaly目录ZIP和索引。训练插件的ZIP随附便携Python、策略和桌宠。发布时先上传并验证ZIP下载地址，再更新仓库根目录的`pluginmaster.json`。 [Anomaly第三方插件发布规则](https://github.com/AnomalyNTE/Anomaly/blob/main/docs/developer-guide/plugin-distribution.md)
