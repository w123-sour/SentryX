"""WebRTC 信令与 aiortc PeerConnection 骨架。

DEPRECATED —— 历史骨架，生产 app 刻意不挂载：
- 本包只由 tests/conftest.py 的 legacy fixture 挂载，供历史回归测试使用；
- 生产语音走 companion.voice 域经 8765 信令代理，不用本包；
- main.py 的 create_app() 不含本包 router；勿在此新增业务或挂进生产。
  注：peer.py 的 create_answer() 仍接收并打印 elder_id（涉 N-7 日志脱敏），
  因本包不进生产链路故当前无隐私暴露；如将来启用须先移除该字段。
"""
