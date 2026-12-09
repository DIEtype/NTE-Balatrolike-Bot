# NTE-Balatrolike-Bot · Windows运行包

在Anomaly中打开黑羽策略助手，查看出牌建议、执行动作，并从桌宠气泡看结果。

1. 确认Anomaly Runtime已完整解压，关闭游戏和旧训练器，再解压本包。已使用插件源安装的用户可以在Anomaly里更新两个插件。[Anomaly下载](https://github.com/AnomalyNTE/Anomaly/releases)
2. 双击`一键安装.cmd`。如出现目录选择，选择包含`AnomalyLauncher.exe`和`Anomaly`子目录的Runtime根目录。运行包自带Python，Anomaly Tools可用时会额外校验插件。
3. 进入游戏，在Anomaly启用**黑羽策略训练**与**Balatro手牌采集**，点击**打开训练器**。

连续执行时，人工操作改变盘面后会等到读盘稳定，再按最新盘面重新规划。

日常出牌、商店和卡包不需要额外组件。定向特效（客流、翻新、拆除）由采集插件 1.0.12 起直接提交，不需要 CityPaver 或截图。摆牌助手只用于商店标定和画面牌名等可选场景（用 `CITYPAVER_BOARD_HELPER` 指向其目录）。 [项目仓库](https://github.com/DIEtype/NTE-Balatrolike-Bot)
