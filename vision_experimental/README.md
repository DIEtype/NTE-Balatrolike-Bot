# 实验视觉方案

视觉实验通过画面颜色、形状和文字识别页面、牌槽、商店及菜单按钮。可以用自己的游戏截图检验几何识别。卡名、货位和菜单模板识别需要对应分辨率的校准资料。 [页面分类](chapter_screen.py) · [手牌识别](vision.py) · [商店识别](shop_vision.py)

从仓库根目录运行，将图片路径换成要测试的截图。

```powershell
python -m pip install -r requirements.txt -r vision_experimental/requirements.txt
python -B -X utf8 vision_experimental/probe.py path-to-your-image.png
```

可加`--hand-region LEFT TOP RIGHT BOTTOM`检查画面中指定范围的牌槽轮廓。如需单独调试OCR或商店识别，可配置`NTE_BOT_VISION_INPUTS`指向自备的`chapter_labels.json`、`shop_hud.json`、`shop-reference.json`和`icons.json`所在目录。完整摆牌助手（nte-board-bot）是可选的截图识别组件，不随本仓库分发；用`CITYPAVER_BOARD_HELPER`指向它的目录后，可用于商店标定和画面牌名。定向特效已由采集插件 1.0.12 直接提交，不再依赖画面手势。旧截图匹配的额外模板可放进`NTE_BOT_LOCAL_INPUTS`指定目录下的`vision`子目录。
