# MCP tools

These guides show how to let AI assistants call your Python functions through the [Model Context Protocol](https://modelcontextprotocol.io/) (MCP), from any supported framework. [MCP](../reference/mcp.md) lists the parameters, the routes served, and the limits.

Install the `mcp` extra, for example `pip install "baseroute[flask,mcp]"`. It installs [FastMCP](https://gofastmcp.com/), which provides the server.

## How to serve MCP tools

Call `router.mcp()` and register functions on the server it returns:

```python
from baseroute import Router

router = Router(prefix="/api")
mcp = router.mcp()

stock = {"plumbus": 5, "portal-gun": 2}


@mcp.tool
def get_stock(item: str) -> int:
    """Get the number of units of an item in stock."""
    return stock.get(item, 0)
```

Then apply the router to an app as usual:

```python
from flask import Flask

app = router.apply(Flask(__name__))
```

The server is at `/api/mcp`. To use another path, pass it: `router.mcp("/assistant")`. The docstring and annotations tell clients what the tool does and what it takes.

With the app running on port 8000, FastMCP's command line client (`pip install fastmcp`) can list and call the tools:

```bash
fastmcp list http://127.0.0.1:8000/api/mcp
fastmcp call http://127.0.0.1:8000/api/mcp get_stock item=plumbus
```

The returned object is a `FastMCP` server, so it also takes [resources](https://gofastmcp.com/docs/servers/resources) and [prompts](https://gofastmcp.com/docs/servers/prompts).

## How to use one function as a route and a tool

Stack the two decorators:

```python
@mcp.tool
@router.get("/items/{item}/stock")
def get_item_stock(item: str) -> int:
    """Get the number of units of an item in stock."""
    return stock.get(item, 0)
```

This works for functions whose parameters are all values a client can send. A handler that takes a `Request` or `BackgroundTasks` needs a separate function for the tool. For one that takes an `Identity`, see [the next guide](#how-to-require-authentication-for-tools).

## How to require authentication for tools

Add authentication middleware to the router that serves the tools. It runs for MCP requests as it does for routes. In a tool, `current_request()` returns the request that called it:

```python
from baseroute import APIKey, Router, current_request

private = Router(prefix="/private", middleware=[APIKey({"k3y-for-billing": "billing"})])
private_mcp = private.mcp()


@private_mcp.tool
def caller() -> str:
    """Get the name of the service that called this tool."""
    return current_request().identity.subject


router.include(private)
```

Requests without a valid key get 401. Configure the MCP client to send the key in the `x-api-key` header.

An `Identity` parameter on a tool raises `TypeError`, because MCP clients would fill it in themselves. To share such a handler with a route, give the parameter a FastMCP dependency, which hides it from clients:

```python
from typing import Annotated

from fastmcp.dependencies import Depends

from baseroute import Identity

Caller = Annotated[Identity, Depends(lambda: current_request().identity)]


@private_mcp.tool
@private.get("/whoami")
def whoami(identity: Caller) -> str:
    return identity.subject
```

## How to let MCP clients log in with OAuth

`OAuthBearer` accepts tokens that a client already has. For clients that find the authorization server and sign the user in themselves, pass a [FastMCP auth provider](https://gofastmcp.com/docs/servers/auth/authentication) instead:

```python
from fastmcp.server.auth import RemoteAuthProvider
from fastmcp.server.auth.providers.jwt import JWTVerifier

verifier = JWTVerifier(jwks_uri="https://auth.example.com/jwks.json", issuer="https://auth.example.com", audience="inventory")
auth = RemoteAuthProvider(token_verifier=verifier, authorization_servers=["https://auth.example.com"], base_url="https://api.example.com")

account = Router(prefix="/account")
account_mcp = account.mcp(auth=auth, allowed_hosts=["api.example.com"])
router.include(account)
```

`base_url` is the public URL of the app, without the router's prefix. baseroute also serves the provider's discovery routes, here `/.well-known/oauth-protected-resource/api/account/mcp`. In a tool, read the token with FastMCP's `get_access_token()`, since `current_request().identity` is only set by baseroute middleware.

## How to serve MCP on a public host

The server only answers requests whose `Host` is localhost, and refuses others with 421. List the hosts at which clients reach the app:

```python
public = Router(prefix="/public")
public_mcp = public.mcp(allowed_hosts=["api.example.com"])
```

Behind a proxy, list the host that the proxy sends to the app. To set the hosts at deployment, use the environment variable `FASTMCP_HTTP_ALLOWED_HOSTS='["api.example.com"]'`.

Clients that run in a browser also send an `Origin` header, and get 403 unless it matches the URL at which the app sees the request. Allow other origins with `FASTMCP_HTTP_ALLOWED_ORIGINS='["https://app.example.com"]'`. This is needed for origins that [`CORS`](middleware.md) middleware allows, and for the app's own `https` origin when a proxy passes requests to it over `http`.
