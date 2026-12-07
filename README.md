# NTE-Balatrolike-Bot

《异环》「铺满全城」黑羽难度10的策略工具。v108负责选动作，Anomaly插件读取局面并提交当前动作，桌宠用气泡和表情显示策略与回执。模拟器和实验视觉方案可以单独运行。

[Windows运行包](https://github.com/DIEtype/NTE-Balatrolike-Bot/releases/tag/v108-review) · [第三方来源](THIRD_PARTY.md) · [致谢](#致谢)

## 源码分工

| 模块 | 负责什么 | 依托的研究或项目 |
| --- | --- | --- |
| [Anomaly执行插件](execution/README.md) | 在Anomaly中打开桌面程序，读取手牌、策略槽和关卡，把v108的动作转成当前宿主请求并复核回执 | Anomaly的公开SDK及宿主服务。CityPaver源码是实机执行链路的关键参考，定向客流可调用其服务 |
| [模拟器与v108](simulation/README.md) | 按种子生成对局、运行策略、复算结算和追踪动作差异。v108的评分和备选比较复用同一个模型 | 本项目对608116配置的整理、实机结算对账、模拟训练及商店回放 |
| [Live2D与桌宠](live2d/README.md) | 把选牌、结算和过关反馈转成动画和气泡。另有Cubism模型预览器 | 本项目的桌宠演出与动作设计。Cubism预览由本机的Live2D Cubism Core驱动 |
| [实验视觉方案](vision_experimental/README.md) | 从用户选择的本地画面验证页面、手牌轮廓、商店与控件识别 | 本项目摆牌助手的图像识别、几何标定和OCR实验 |

执行插件和模拟器共用v108及规则模型。Windows包带上执行所需的这部分源码、桌宠动画和Python运行时。种子测评、Cubism工程预览和实验视觉属于上表的源码入口。

## 下载后启动

1. 安装Anomaly宿主，解压Windows运行包，关闭正在运行的游戏和旧训练器。[Anomaly平台仓库](https://github.com/AnomalyNTE/Anomaly) · [Anomaly下载](https://github.com/AnomalyNTE/Anomaly/releases)
2. 双击`一键安装.cmd`。若未识别到Anomaly安装位置，选择包含`Anomaly`和`Tools`的目录。
3. 进入游戏，在Anomaly启用**黑羽策略训练**与**Balatro手牌采集**，然后点**打开训练器**。程序默认选中v108，可先看建议，再选择执行一步或连续执行。

实机采集和执行取决于当前客户端构建及宿主服务。遇到需要视觉辅助的场景时，可按实验视觉说明提供自己的模板和本地摆牌助手。 [执行插件说明](execution/README.md) · [实验视觉说明](vision_experimental/README.md)

## 致谢

**Shout-out to `@b1ank`！** 感谢提供CityPaver（铺满全城助手）源码。它帮我们打通了从策略决策到实机动作的链路，尤其是把客流牌用到指定建筑这一环。 [接口来源与许可](THIRD_PARTY.md#citypaver)
