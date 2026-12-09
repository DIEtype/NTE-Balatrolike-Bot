<h1 align="center">黑羽策略助手</h1>

<p align="center">《异环》「铺满全城」黑羽难度10助手。曳尔沐会告诉你她准备怎么打。</p>

<p align="center">
  <a href="#开始使用"><strong>在Anomaly里安装</strong></a>
  &nbsp;·&nbsp;
  <a href="https://github.com/DIEtype/NTE-Balatrolike-Bot/releases/latest">下载Windows运行包</a>
</p>

<p align="center">
  <img src="docs/desk-pet-preview.png" width="460" alt="曳尔沐桌宠给出换牌建议" />
</p>

## 开始使用

在Anomaly的**插件 → 第三方插件**中开启第三方插件，点击**添加插件源**，粘贴下面的地址并应用。 [Anomaly平台与下载](https://github.com/AnomalyNTE/Anomaly/releases)

```text
https://raw.githubusercontent.com/DIEtype/NTE-Balatrolike-Bot/main/pluginmaster.json
```

1. 回到**可用**，刷新列表，安装**Balatro 手牌采集**和**黑羽策略训练**。
2. 进入**已安装**，先启用手牌采集，再启用策略训练。
3. 在**黑羽策略训练**面板点击**打开训练器**。第一次打开时，程序会准备桌面组件。

旧版出现`plugin activation failed`时，先在Anomaly的**更新**列表刷新并更新这两个插件，再重新启动游戏。如果还会报错，可以附上Anomaly版本和Runtime日志的插件错误行。 [Anomaly故障排查](https://github.com/AnomalyNTE/Anomaly/blob/main/docs/user-guide/troubleshooting.md)

也可以退出游戏后解压Windows运行包，双击`一键安装.cmd`，选择Anomaly Runtime的解压根目录。两种安装方式都从Anomaly面板打开训练器。 [Windows运行包](https://github.com/DIEtype/NTE-Balatrolike-Bot/releases/latest)

在训练器里可以只看建议、执行一步，或让助手连续打。连续执行时可以人工出手，助手会等同一局的盘面稳定后重新规划。遇到仍未回执的动作会暂停。桌宠会用气泡显示策略建议和执行结果。

## 定向特效与可选组件

定向特效（客流、翻新、拆除）由采集插件直接调用游戏的 `RequestUseEmpowerCardWithRequestID` 提交，并在提交前用 `CanUseEmpowerCardOnBuilding` 向引擎确认目标，不需要 CityPaver，也不需要截图。请让**采集插件保持 1.0.12 及以上**。

日常出牌、商店和卡包同样只需要 Anomaly SDK。以下组件只影响可选能力：

- **CityPaver 0.3.36+**：只在采集插件低于 1.0.12 时作为定向客流的备用通道；新版不再需要。CityPaver 是 `@b1ank` 的第三方插件，不随本项目分发。
- **摆牌助手（nte-board-bot）**：用于商店标定、画面牌名等纯画面场景；定向特效不再依赖它。用环境变量 `CITYPAVER_BOARD_HELPER` 指向它的目录即可。

Anomaly 的 `tools` 包（`Anomaly-3.1.2-tools.zip`）与 Runtime 分开发布；训练器不要求安装它，已安装时会优先用其中的 `anomaly-cli.exe` 枚举组件。

## 源码与来源

- **执行插件**通过Anomaly的SDK读牌、提交策略动作并核对游戏回执。 [执行插件](execution/README.md) · [Anomaly平台](https://github.com/AnomalyNTE/Anomaly)
- **模拟器与策略**用整理过的游戏规则推演对局，结合实机计分对账和商店回放比较决策。 [模拟器与策略](simulation/README.md)
- **桌宠与Live2D**用项目的动画和气泡表现策略过程。预览器依托Live2D Cubism。 [桌宠与Live2D](live2d/README.md)
- **实验视觉**沿用摆牌助手的图像识别与标定研究，可以拿本地画面测试手牌和商店识别。 [实验视觉](vision_experimental/README.md)

## 致谢

特别感谢 **`@b1ank`** 提供CityPaver（铺满全城助手）源码，帮助我们把策略接到实机，尤其是对指定建筑施加客流。 [CityPaver来源](THIRD_PARTY.md#citypaver)

项目自有代码采用AGPL-3.0，桌宠素材适用单独声明。 [项目许可](LICENSE) · [第三方来源与素材声明](THIRD_PARTY.md)
