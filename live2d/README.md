# Live2D与桌宠

桌面程序的动作反馈由策略决定、宿主回执及当前局面触发。Windows运行包使用透明动画帧显示桌宠，可在桌面程序里打开桌宠窗口。这里保留桌宠播放器、动画帧和Cubism预览源码。 [桌宠播放器](pet/recording_pet.py) · [策略事件映射](../execution/trainer/pet_reactions.py)

Cubism预览工程使用本机Cubism Core。预览器读取`studio`下自备的兼容模型、纹理、演出模型和网格对应数据。所需路径由预览源码定义。已有兼容资源时，可在`studio`中用JDK 17编译，再启动预览器。 [预览源码](studio/viewer/StudioServer.java) · [Live2D Cubism](https://www.live2d.com/en/cubism/)

```powershell
javac -encoding UTF-8 -cp 'D:\Live2D Cubism 5.3\app\lib\Live2DCubismCore.jar' -d viewer viewer/StudioServer.java
.\start.ps1 -CubismRoot 'D:\Live2D Cubism 5.3'
```
