<h1 align="center">黑羽策略助手</h1>

<p align="center">《异环》「铺满全城」黑羽难度10助手。曳尔沐会告诉你她准备怎么打。</p>

<p align="center">
  <a href="https://github.com/DIEtype/NTE-Balatrolike-Bot/releases/latest"><strong>获取Windows运行包</strong></a>
  &nbsp;·&nbsp;
  <a href="#开始使用">开始使用</a>
</p>

<p align="center">
  <img src="docs/desk-pet-preview.png" width="460" alt="曳尔沐桌宠给出换牌建议" />
</p>

## 开始使用

1. 安装Anomaly。 [Anomaly平台与下载](https://github.com/AnomalyNTE/Anomaly/releases)
2. 退出游戏，解压Windows运行包并双击`一键安装.cmd`。如有提示，选择Anomaly安装目录。
3. 进游戏后，在Anomaly启用**黑羽策略训练**和**Balatro手牌采集**，点击**打开训练器**。

在训练器里可以只看建议、执行一步，或让助手连续打。桌宠会用气泡显示策略建议和执行结果。

## 源码与来源

- **执行插件**通过Anomaly的SDK读牌、提交策略动作并核对游戏回执。 [执行插件](execution/README.md) · [Anomaly平台](https://github.com/AnomalyNTE/Anomaly)
- **模拟器与策略**用整理过的游戏规则推演对局，结合实机计分对账和商店回放比较决策。 [模拟器与策略](simulation/README.md)
- **桌宠与Live2D**用项目的动画和气泡表现策略过程。预览器依托Live2D Cubism。 [桌宠与Live2D](live2d/README.md)
- **实验视觉**沿用摆牌助手的图像识别与标定研究，可以拿本地画面测试手牌和商店识别。 [实验视觉](vision_experimental/README.md)

## 致谢

特别感谢 **`@b1ank`** 提供CityPaver（铺满全城助手）源码，帮助我们把策略接到实机，尤其是对指定建筑施加客流。 [CityPaver来源](THIRD_PARTY.md#citypaver)

项目自有代码采用AGPL-3.0，桌宠素材适用单独声明。 [项目许可](LICENSE) · [第三方来源与素材声明](THIRD_PARTY.md)
