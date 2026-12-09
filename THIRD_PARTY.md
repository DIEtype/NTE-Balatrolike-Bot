# 第三方来源与许可

## Anomaly

Anomaly提供《异环》的插件平台、SDK和管理工具。本项目制作运行在这个平台上的训练器和采集插件包。 [Anomaly平台仓库](https://github.com/AnomalyNTE/Anomaly) · [第三方插件文档](https://github.com/AnomalyNTE/Anomaly/blob/main/docs/user-guide/third-party-plugins.md)

## CityPaver

感谢`@b1ank`提供CityPaver源码，为策略到实机动作的衔接提供了关键参考。仓库留存的接口头文件来自CityPaver 0.3.35。采集插件1.0.12起直接调用游戏的`RequestUseEmpowerCardWithRequestID`完成定向特效（客流、翻新、拆除），不再依赖CityPaver；旧版采集插件仍可选用CityPaver 0.3.36及以上的定向客流服务。CityPaver本体不随本项目分发。 [车流服务接口](execution/vendor/city-paver/traffic_service.hpp) · [AGPL-3.0许可](execution/vendor/city-paver/LICENSE)

## 桌宠素材

桌宠动画、贴图、姿态素材及预览图随项目展示和运行包提供，其版权与再分发授权由各权利方管理。角色形象权利归原权利方。 [Live2D与桌宠](live2d/README.md)

## 模型和运行时

- 模拟器基于本项目整理的游戏规则字段和结算观察编写。原始游戏素材及角色权利归相应权利方。
- Live2D预览器使用Cubism Editor安装目录中的Cubism Core。 [Live2D Cubism](https://www.live2d.com/en/cubism/)
- Windows包附带CPython、Tcl/Tk、NumPy和Pillow，各组件许可随运行时目录分发。视觉实验另用SciPy。

## 项目代码

本项目自有程序代码及构建脚本采用AGPL-3.0-only。第三方组件继续适用其各自的许可。 [AGPL-3.0完整条款](LICENSE)
