"""API v1 模块。

DEPRECATED —— 历史回归测试基座，生产 app 刻意不挂载：
- 本包路由只由 tests/conftest.py 的 legacy fixture 挂载，供历史适配器回归测试使用；
- main.py 的 create_app() 挂载的是 platform / care / dialogue / services 各域的 api.py，
  它们自身已带 prefix="/api/v1"，与本包路径重叠——再把本包挂进生产会路由冲突；
- 勿在此新增业务端点，新端点写进对应域的 api.py。
"""
