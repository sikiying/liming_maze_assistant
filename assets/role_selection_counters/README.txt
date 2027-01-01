角色选择右上角人数模板（833×469 基准图）

用途：接口返回候选角色及应选人数；此处图片只用于确认本地点击后的已选人数。
不允许通过图片人数覆盖接口配额，也不允许把一次点击直接当作选择成功。

原始模板 0/3、1/3、2/3、3/3 来自 tests/fixtures/initial_role_selection_*_of_3.png。
0/1 来自 tests/fixtures/role_selection_bottom_0_of_1.png。
1/1 及 0/2、1/2、2/2 由上述实拍数字字形组合，是参考模板，不是真实操作截图。
生成脚本：.build_tmp/make_role_counter_templates.py。

识别限制：白色背景、字形匹配得分及最佳/次佳差距；不确定时返回未知。
有 OCR 时可继续兜底。关闭 OCR 或 OCR 子进程故障时不影响图片人数识别。
回归测试：tests/test_role_selection_counter.py。
