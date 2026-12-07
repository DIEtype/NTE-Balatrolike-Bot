# 黑羽N10模拟器与v108

模拟器从固定种子推演选关、发牌、摆放、结算、商店和跨关，覆盖155个卡牌ID。规则输入来自608116配置的机械字段，计分边界曾用实机结算核对。v108在这一模型里做策略比较，并与实机执行共用`Policy.choose(state, legal)`入口。 [训练入口](arena.py) · [v108策略](candidate/v108.py)

从仓库根目录运行。使用Python 3.13及项目依赖。

```powershell
python -m pip install -r requirements.txt
python -B -X utf8 simulation/arena.py run --seed 42
python -B -X utf8 simulation/arena.py run --seeds validation --output validation.jsonl
python -B -X utf8 simulation/results/test_simulator_alignment.py -v
```

训练策略可以读取接下来的发牌顺序。灵感牌及购地动作受限，打开纯灵感卡包后会放弃领取。`run`可用`--trace`导出逐动作轨迹。`accept --frames <本机文件.jsonl.gz>`接受自备的观测帧，用于转译验证。公开的回归代码使用程序构造的场景。

修订后的历史验证口径下，v108在10个验证种子中有6局通过第24关，1局单关达到11亿，最高单关为2,042,219,300分。随机配发的分布和单次结算超出正int32范围的入账仍有待校准。 [规则回归](results/test_simulator_alignment.py)
