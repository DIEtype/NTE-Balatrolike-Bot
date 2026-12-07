# 黑羽N10模拟器与v108

模拟器从固定种子推演选关、发牌、摆放、结算、商店和跨关，覆盖155个卡牌ID。规则输入来自正式服版本配置的机械字段，计分边界用实机结算核对。v108在这一模型里做策略比较，并与实机执行共用`Policy.choose(state, legal)`入口。 [训练入口](arena.py) · [v108策略](candidate/v108.py)

从仓库根目录运行。使用Python 3.13及项目依赖。

```powershell
python -m pip install -r requirements.txt
python -B -X utf8 simulation/arena.py run --seed 42
python -B -X utf8 simulation/arena.py run --seeds validation --output validation.jsonl
python -B -X utf8 simulation/results/test_simulator_alignment.py -v
```

训练策略可以读取接下来的发牌顺序。训练中禁用灵感牌动作和购地，打开纯灵感卡包后会放弃领取。给`run`加上`--trace`可导出逐动作轨迹。用`accept --frames .\observations.jsonl.gz`可检查动作转译，文件路径换成要验证的gzip JSONL观测记录。

[规则回归](results/test_simulator_alignment.py)
