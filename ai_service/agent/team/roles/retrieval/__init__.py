"""检索组（consult / research / knowledge）：声明式配置 + 薄适配器。

本包只做三件事：
1. ``spec.py`` 加载并校验 ``configs/*.json``（动作、预算、工具白名单、适配器入口）；
2. ``adapters/*`` 把任务输入转成现有模块的参数、调用、再把返回值转成统一信封；
3. ``runner.py`` 复用 ``tasks/team_runner.py`` 的鉴权/预算/检查点，把「模拟调用」
   换成「调用适配器」。

不新增检索、过滤、评级或证据整理算法：所有业务判断留在
``services/``、``kb_forge/``、``pipeline_v32`` 等既有实现里。
"""
