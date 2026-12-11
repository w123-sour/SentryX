"""Day02 G1 SupportGateway：同人低敏偏好直读直写，来源保留、同源幂等。"""

from companion.contracts.ports import AuthContext
from companion.services.repos import PreferenceStore


class PreferenceDenied(Exception):
    """无权读写个人偏好。异常名与 code 冻结，message 文案不冻结。"""

    code = "FORBIDDEN"

    def __init__(self, message: str = "当前身份不可读取个人偏好。") -> None:
        super().__init__(message)


class SupportGateway:
    """进程内直调合同：返回裸值不包信封，generic 或无 elder_id 一律拒绝。"""

    def __init__(self, repo: PreferenceStore) -> None:
        self._repo = repo

    async def get_preferences(self, auth_context: AuthContext) -> list[dict[str, object]]:
        elder_id = self._require_elder(auth_context)
        return await self._repo.list_active(elder_id)

    async def remember_preference(
        self, key: str, value: str, source_event_id: str, auth_context: AuthContext
    ) -> dict[str, object]:
        elder_id = self._require_elder(auth_context)
        return await self._repo.remember(elder_id, key, value, source_event_id)

    @staticmethod
    def _require_elder(auth_context: AuthContext) -> str:
        if auth_context.identity_mode == "generic" or auth_context.elder_id is None:
            raise PreferenceDenied()
        return auth_context.elder_id
