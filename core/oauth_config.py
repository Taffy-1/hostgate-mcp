from dataclasses import dataclass
from pathlib import Path
import tomllib


OFFLINE_ACCESS_SCOPE = (
    "offline_access"
)


@dataclass(frozen=True)
class OAuthSettings:

    version: int

    public_base_url: str

    issuer_url: str

    resource_url: str

    # Resource server scopes.
    #
    # These are permissions required by MCP
    # resources. offline_access must never
    # appear here.
    scopes: list[str]

    access_token_ttl_seconds: int

    authorization_code_ttl_seconds: int

    allow_dynamic_client_registration: bool

    refresh_token_ttl_seconds: int = (
        30 * 24 * 60 * 60
    )

    def __post_init__(self):

        if (
            OFFLINE_ACCESS_SCOPE
            in self.scopes
        ):
            raise ValueError(
                "offline_access must not "
                "be included in resource "
                "scopes."
            )


    @property
    def authorization_scopes(
        self,
    ) -> list[str]:

        """
        OAuth authorization scopes.

        Includes offline_access because it is
        an authorization capability, not an
        MCP resource permission.
        """

        return list(
            dict.fromkeys(
                [
                    *self.scopes,
                    OFFLINE_ACCESS_SCOPE,
                ]
            )
        )


def load_oauth_config(
    path: str | Path = "config/oauth.toml"
) -> OAuthSettings:

    path = Path(path)

    if not path.exists():

        raise FileNotFoundError(
            f"OAuth config not found: {path}"
        )


    with path.open(
        "rb"
    ) as f:

        data = tomllib.load(f)


    if data.get("version") != 1:

        raise ValueError(
            "Unsupported OAuth config version"
        )


    oauth = data.get(
        "oauth"
    )

    if oauth is None:

        raise ValueError(
            "Missing [oauth] section"
        )


    required = [

        "public_base_url",

        "issuer_url",

        "resource_url",

        "scopes",

        "access_token_ttl_seconds",

        "authorization_code_ttl_seconds",

        "allow_dynamic_client_registration",
    ]


    for key in required:

        if key not in oauth:

            raise ValueError(
                f"Missing OAuth field: {key}"
            )


    resource_scopes = list(
        oauth["scopes"]
    )


    if (
        OFFLINE_ACCESS_SCOPE
        in resource_scopes
    ):

        raise ValueError(
            "offline_access must not be "
            "listed in [oauth].scopes"
        )


    raw_refresh_token_ttl = oauth.get(
        "refresh_token_ttl_seconds",
        30 * 24 * 60 * 60,
    )


    if isinstance(
        raw_refresh_token_ttl,
        bool,
    ):

        raise ValueError(
            "refresh_token_ttl_seconds "
            "must be a positive integer"
        )


    try:

        refresh_token_ttl_seconds = int(
            raw_refresh_token_ttl
        )

    except (
        TypeError,
        ValueError,
    ) as exc:

        raise ValueError(
            "refresh_token_ttl_seconds "
            "must be a positive integer"
        ) from exc


    if (
        refresh_token_ttl_seconds
        <=
        0
    ):

        raise ValueError(
            "refresh_token_ttl_seconds "
            "must be positive"
        )


    return OAuthSettings(

        version=data["version"],

        public_base_url=(
            oauth["public_base_url"]
        ),

        issuer_url=(
            oauth["issuer_url"]
        ),

        resource_url=(
            oauth["resource_url"]
        ),

        scopes=resource_scopes,

        access_token_ttl_seconds=int(
            oauth[
                "access_token_ttl_seconds"
            ]
        ),

        authorization_code_ttl_seconds=int(
            oauth[
                "authorization_code_ttl_seconds"
            ]
        ),

        allow_dynamic_client_registration=bool(
            oauth[
                "allow_dynamic_client_registration"
            ]
        ),

        refresh_token_ttl_seconds=(
            refresh_token_ttl_seconds
        ),
    )
