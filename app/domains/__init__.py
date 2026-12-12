"""DomainPack 注册入口：导入即自动挂载内置领域包（general + ad_studio）。"""

from app.domains.ad_studio.pack import AD_STUDIO_DOMAIN_PACK
from app.domains.base import DomainPack
from app.domains.general.pack import GENERAL_DOMAIN_PACK
from app.domains.registry import (
    DEFAULT_DOMAIN_REGISTRY,
    DomainNotFoundError,
    DomainRegistry,
)

DEFAULT_DOMAIN_REGISTRY.register(GENERAL_DOMAIN_PACK)
DEFAULT_DOMAIN_REGISTRY.register(AD_STUDIO_DOMAIN_PACK)

__all__ = [
    "AD_STUDIO_DOMAIN_PACK",
    "DEFAULT_DOMAIN_REGISTRY",
    "DomainNotFoundError",
    "DomainPack",
    "DomainRegistry",
    "GENERAL_DOMAIN_PACK",
]
