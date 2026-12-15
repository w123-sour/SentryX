"""WebRTC 信令与 aiortc PeerConnection 骨架。

DEPRECATED —— 历史骨架，生产 app 刻意不挂载：
- 本包只由 tests/conftest.py 的 legacy fixture 挂载，供历史回归测试使用；
- 生产语音走 companion.voice 域经 8765 信令代理，不用本包；
- main.py 的 create_app() 不含本包 router；勿在此新增业务或挂进生产。
  注：peer.py 的 create_answer() 已移除 elder_id 参数、日志改打 session_id（N-7 日志脱敏已闭合）；
  signaling.py 仍保留 tool_elder_id(ctx) 作身份闸门，但闸门结果不再传入日志或 create_answer。
"""
