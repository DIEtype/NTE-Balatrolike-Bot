# Anomaly执行插件

Anomaly负责加载插件、提供宿主服务和管理生命周期。本项目在此基础上实现训练器入口与手牌采集。 [Anomaly平台仓库](https://github.com/AnomalyNTE/Anomaly) · [Anomaly插件开发文档](https://github.com/AnomalyNTE/Anomaly/blob/main/docs/developer-guide/plugin-development.md)

| 入口 | 职责 |
| --- | --- |
| [训练器插件](trainer/launcher.cpp) | 在Anomaly中打开桌面程序，把当前宿主与会话目录关联起来 |
| [采集与执行插件](collector/collector.cpp) | 读取当前牌局，提交绑定到该局面和版本的动作，保存回执 |
| [策略转译](trainer/policy_bridge.py) | 读取观测，调用v108，校验合法动作，观察请求的后态 |
| [桌面程序](trainer/trainer_gui.py) | 显示当前策略、局面、执行状态与桌宠 |

定向客流可使用CityPaver 0.3.36及以上版本的服务。插件清单声明了该依赖，其他功能按宿主提供的服务运行。 [采集插件清单](collector/manifest.json) · [CityPaver来源与许可](../THIRD_PARTY.md#citypaver)

## 构建

在仓库根目录运行。原生部分需要Anomaly SDK和Windows x64 MSVC Build Tools。

```powershell
.\build.ps1 -AnomalyRoot 'D:\Anomaly'
.\install.ps1 -AnomalyRoot 'D:\Anomaly'
```

安装到`Anomaly/plugins`。本项目的运行时和记录位于Anomaly根目录的`Research/NTE-Balatrolike-Bot`。从源码制作用于分发的Windows包时，在装好`requirements.txt`的Windows x64 Python 3.13环境中执行`python pack-runtime.py`。
