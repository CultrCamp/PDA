"""Only trusted per-process configuration determines the network destination."""

from ipaddress import ip_address
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Target(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, hide_input_in_errors=True
    )
    endpoint: str = Field(max_length=2048)
    address: str = ""
    token: str | None = Field(
        default=None, repr=False, exclude=True, min_length=1, max_length=8192
    )
    timeout: float = Field(default=5.0, gt=0, le=8)
    options: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_destination(self) -> Target:
        if self.endpoint == "knowledge://shared":
            if (
                self.address
                or self.token
                or self.options.get("collection")
                not in {"knowledge", "infrastructure", "external"}
            ):
                raise ValueError("invalid_local_knowledge_scope")
            return self
        ip = ip_address(self.address)
        if (
            ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_unspecified
            or ip.is_reserved
            or "%" in self.address
            or getattr(ip, "ipv4_mapped", None)
        ):
            raise ValueError("address_denied")
        url = urlsplit(self.endpoint)
        if (
            not url.hostname
            or url.username is not None
            or url.fragment
            or url.port == 0
            or "\\" in self.endpoint
            or not self.endpoint.isascii()
            or any(ord(c) <= 32 or ord(c) == 127 for c in self.endpoint)
        ):
            raise ValueError("endpoint_denied")
        if self.token and url.scheme not in {"https", "mqtts", "imaps"}:
            raise ValueError("plaintext_credentials_denied")
        return self
