# Live2D与桌宠

桌面程序的动作反馈由策略决定、宿主回执及当前局面触发。Windows运行包使用透明动画帧显示桌宠，可在桌面程序里打开桌宠窗口。这里保留桌宠播放器、动画帧和Cubism预览源码。 [桌宠播放器](pet/recording_pet.py) · [策略事件映射](../execution/trainer/pet_reactions.py)

独立预览需要Cubism Editor、JDK 17和兼容的模型资源。按预览源码列出的文件名，把模型、纹理和网格对应数据放入`studio`。在`studio`目录运行下列命令，并输入Cubism Editor的安装根目录。 [模型与纹理读取路径](studio/viewer/StudioServer.java) · [Live2D Cubism](https://www.live2d.com/en/cubism/)

```powershell
$CubismRoot = Read-Host 'Cubism Editor 安装根目录'
$CoreJar = Join-Path $CubismRoot 'app/lib/Live2DCubismCore.jar'
javac -encoding UTF-8 -cp $CoreJar -d viewer viewer/StudioServer.java
.\start.ps1 -CubismRoot $CubismRoot
```
