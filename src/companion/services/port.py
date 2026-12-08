"""Day02 G1 ServicesPort 分发骨架：HTTP 层鉴权后经此进入本域业务。"""

from companion.contracts.ports import AuthContext
from companion.platform.http import ContractError
from companion.services.api import MediaList
from companion.services.repos import MediaRepo


class ServicesPort:
    """按公开 operation_id 分发；未实现的 operation 暂抛，由测试驱动逐日补。"""

    def __init__(self, repo: MediaRepo) -> None:
        self._repo = repo

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        match operation:
            case "search_media":
                filters = arguments["filters"]
                assert isinstance(filters, MediaList)
                return self._repo.find(filters)
            case _:
                raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "该功能的服务尚未接入。")
