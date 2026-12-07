"""System One 快决策：接口 + mock 实现 + 可替换工厂。"""

from companion.system_one.base import Decision, Intent, SystemOneClassifier
from companion.system_one.mock import MockClassifier, get_classifier

__all__ = ["Decision", "Intent", "MockClassifier", "SystemOneClassifier", "get_classifier"]
