# Authentication

The middleware below set `identity` on the connection, check HTTP requests and websockets alike, and describe themselves to the [OpenAPI](openapi.md) document. A failed websocket check closes the connection with 1008 and the error detail as the reason, before the connection is accepted.

## APIKey

`APIKey(keys=(), *, verify=None, header="x-api-key", query="api_key", cookie=None, authorization="ApiKey", required=True, scheme_name="APIKey")`

| Parameter                   | Description                                                                                                                                                                                                                                                          |
| --------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `keys`                      | Valid keys: an iterable of keys, or a mapping of key to subject.                                                                                                                                                                                                     |
| `verify`                    | Called with the key instead of checking `keys`; sync or async. A sync `verify` runs where a sync handler would (see [Handlers](handlers.md)). Returns an `Identity`, a subject `str`, `True` for a valid key without a subject, or a false value for an invalid key. |
| `authorization`             | Scheme read from `Authorization: <scheme> <key>`, compared without case.                                                                                                                                                                                             |
| `header`, `query`, `cookie` | Names of the header, query parameter, and cookie holding the key.                                                                                                                                                                                                    |
| `required`                  | When `False`, a connection without a key passes with `identity` unchanged. An invalid key is still rejected.                                                                                                                                                         |
| `scheme_name`               | Prefix of the OpenAPI security scheme names.                                                                                                                                                                                                                         |

Exactly one of `keys` and `verify` must be given, otherwise `TypeError`. Set a source to `None` to stop reading it. Sources are read in the order `authorization`, `header`, `query`, `cookie`, and the first one present is used. Keys in `keys` are compared by SHA-256 digest.

The identity has `scheme="apiKey"` and, for `keys`, the mapped subject or `None`.

| Condition             | Response              |
| --------------------- | --------------------- |
| No key and `required` | 401 `missing API key` |
| Key not valid         | 401 `invalid API key` |

401 responses carry `WWW-Authenticate: <authorization>` when `authorization` is set.

OpenAPI: one `apiKey` scheme per enabled source, named `<scheme_name>Authorization`, `<scheme_name>Header`, `<scheme_name>Query`, and `<scheme_name>Cookie`. Each is an alternative requirement; with `required=False` an empty requirement is added too.

## BasicAuth

`BasicAuth(users=None, *, verify=None, realm="baseroute", required=True, scheme_name="BasicAuth")`

| Parameter     | Description                                                                                                                                                                                                                                                                       |
| ------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `users`       | Mapping of user name to password.                                                                                                                                                                                                                                                 |
| `verify`      | Called with the user name and password instead of checking `users`; sync or async. A sync `verify` runs where a sync handler would (see [Handlers](handlers.md)). Returns an `Identity`, a subject `str`, `True` to use the user name as the subject, or a false value to refuse. |
| `realm`       | Realm sent in the `WWW-Authenticate` challenge.                                                                                                                                                                                                                                   |
| `required`    | When `False`, a connection without credentials passes with `identity` unchanged. Invalid credentials are still rejected.                                                                                                                                                          |
| `scheme_name` | Name of the OpenAPI security scheme.                                                                                                                                                                                                                                              |

Exactly one of `users` and `verify` must be given, otherwise `TypeError`. Credentials are read from `Authorization: Basic <base64 of name:password>`, with the scheme compared without case, and decoded as UTF-8. The password is everything after the first colon. Passwords in `users` are compared by SHA-256 digest in constant time.

The identity has `scheme="basic"` and the user name as subject, unless `verify` returns another subject or an `Identity`.

| Condition                                              | Response                            |
| ------------------------------------------------------ | ----------------------------------- |
| No Basic credentials and `required`                    | 401 `missing Basic credentials`     |
| Not base64, not UTF-8, or no colon                     | 401 `malformed Basic credentials`   |
| Unknown user, wrong password, or `verify` refuses them | 401 `invalid user name or password` |

401 responses carry `WWW-Authenticate: Basic realm="<realm>", charset="UTF-8"`, which makes browsers ask for a user name and password.

OpenAPI: one `http` scheme with `scheme: basic`, named `scheme_name`; with `required=False` an empty requirement is added too.

## OAuthBearer

`OAuthBearer(*, issuer=None, audience=None, key=None, algorithms=("RS256",), jwks_url=None, metadata_url=None, introspection_url=None, client_id=None, client_secret=None, required=True, leeway=30, cache_seconds=300, timeout=5, websocket_query="access_token", scheme_name="OAuth", openapi_scheme=None)`

Requires the `oauth` extra (PyJWT and httpx2). At least one of `key`, `jwks_url`, `issuer`, and `introspection_url` must be given, otherwise `TypeError`.

| Parameter                    | Description                                                                                                      |
| ---------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `issuer`                     | Expected `iss` claim. Also sets `metadata_url` when that is not given.                                           |
| `audience`                   | Expected `aud`: a string, or a sequence of which the token must contain one. Not checked when `None`.            |
| `key`                        | Verification key for JWTs (a shared secret or public key in a form PyJWT accepts). Skips fetching keys.          |
| `algorithms`                 | Accepted JWT signing algorithms.                                                                                 |
| `jwks_url`                   | URL of the JSON Web Key Set. Defaults to `jwks_uri` from the metadata document.                                  |
| `metadata_url`               | Discovery document URL. Defaults to `<issuer>/.well-known/openid-configuration`.                                 |
| `introspection_url`          | RFC 7662 introspection endpoint. When set, every token is introspected instead of decoded.                       |
| `client_id`, `client_secret` | HTTP Basic credentials for the introspection endpoint.                                                           |
| `required`                   | When `False`, a connection without a token passes with `identity` unchanged. An invalid token is still rejected. |
| `leeway`                     | Seconds of clock skew allowed for `exp`, `nbf`, and `iat`.                                                       |
| `cache_seconds`              | How long fetched keys and introspection results are reused.                                                      |
| `timeout`                    | Seconds before a request to the authorization server fails.                                                      |
| `websocket_query`            | Query parameter read for the token on websockets when no `Authorization` header is present. `None` turns it off. |
| `scheme_name`                | Name of the OpenAPI security scheme.                                                                             |
| `openapi_scheme`             | OpenAPI security scheme object to publish instead of the default.                                                |

Tokens are read from `Authorization: Bearer <token>`, the scheme compared without case.

JWTs must carry `exp`. They are checked for signature, algorithm, expiry, not-before, issuer, and audience. The signing key is chosen by the token's `kid` header, or is the only key in the set when the token has no `kid`. Keys are fetched on first use and again after `cache_seconds`. A token naming an unknown `kid` causes a refetch, at most once every 30 seconds.

Introspected tokens must have `"active": true`. `iss` and `aud`, when present in the answer, must match `issuer` and `audience`. Results are cached per token until `exp` or for `cache_seconds`, whichever is sooner, for up to 1024 tokens.

The identity has `scheme="bearer"`, `subject` from `sub`, `claims` with every claim, and `scopes` from `scope` (space-separated) or `scp` (a list).

| Condition                                                   | Response                                                                       |
| ----------------------------------------------------------- | ------------------------------------------------------------------------------ |
| No token and `required`                                     | 401, `WWW-Authenticate: Bearer`                                                |
| Token fails a check                                         | 401, `WWW-Authenticate: Bearer error="invalid_token", error_description="..."` |
| Authorization server unreachable, or its answer is not JSON | 503                                                                            |

| Method                                         | Description                                                                   |
| ---------------------------------------------- | ----------------------------------------------------------------------------- |
| `requires(*scopes)`                            | `requires_scopes(*scopes, scheme=scheme_name)`.                               |
| `async authenticate(conn, *, websocket=False)` | Set `conn.identity` from the token, or raise. Used by `http` and `websocket`. |

OpenAPI: `openapi_scheme` if given; otherwise `openIdConnect` with `metadata_url` when `issuer` is set, else `http` `bearer` (with `bearerFormat: JWT` unless introspecting).

## Sessions

`Sessions(secret, *, cookie="session", max_age=1209600, path="/", domain=None, secure=False, samesite="lax", store=None)`

Middleware that loads a session into `request.session` and `ws.session` from a signed cookie, or, with a `store`, from the store under the session id in a signed cookie.

| Parameter                              | Description                                                                                                                                                  |
| -------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `secret`                               | `str` or `bytes` used to derive the HMAC-SHA256 signing key.                                                                                                 |
| `cookie`                               | Cookie name.                                                                                                                                                 |
| `max_age`                              | Seconds a session stays valid after it was last written, and the cookie's `Max-Age`. `None` makes a browser-session cookie that never expires on the server. |
| `path`, `domain`, `secure`, `samesite` | Cookie attributes. The cookie is always `HttpOnly`.                                                                                                          |
| `store`                                | A [`SessionStore`](#session-stores) holding the session data. Without one, the data is in the cookie.                                                        |

The session is a `dict` whose contents must be JSON-serializable. A missing, malformed, tampered, or expired cookie gives an empty session. After an HTTP request, the cookie is set if the session changed and is not empty, deleted if it changed to empty, and left alone otherwise. Websocket middleware loads the session but never writes it.

| Method           | Description                             |
| ---------------- | --------------------------------------- |
| `dumps(session)` | The signed cookie value for a session.  |
| `loads(value)`   | The session in a cookie value, or `{}`. |

`dumps` and `loads` read and write the cookie without a store.

With a `store`, the cookie holds `<session id>.<signature>`, where the id is 32 random bytes in URL-safe base64. A cookie without a valid signature, or with an id the store has no session for, gives an empty session, and writing that session creates a new id. When the session changes, it is saved under its id with `max_age`; when it changes to empty, it is deleted from the store and the cookie is deleted. Deleting a session from the store ends it for the client that holds its id.

`Connection.session` raises `RuntimeError` when no `Sessions` middleware ran for the connection.

## Session stores

`SessionStore` is a protocol with three async methods:

| Method                                  | Description                                                                                 |
| --------------------------------------- | ------------------------------------------------------------------------------------------- |
| `async load(session_id)`                | The stored session `dict`, or `None` when there is none or it expired.                      |
| `async save(session_id, data, max_age)` | Store `data` under `session_id`, expiring `max_age` seconds from now, or never when `None`. |
| `async delete(session_id)`              | Remove the session, if any.                                                                 |

`MemorySessionStore(max_sessions=100_000)` keeps sessions in the process's memory, as JSON, so `load` returns a copy. Each server process has its own store, and its sessions end when the process exits. Expired sessions are removed when loaded, and every expired session is removed when a new one is saved into a store holding `max_sessions` or more.

## OAuthLogin

`OAuthLogin(*, client_id, client_secret=None, issuer=None, metadata_url=None, authorization_url=None, token_url=None, userinfo_url=None, jwks_url=None, scopes=("openid", "profile", "email"), redirect_uri=None, prefix="/auth", login_path="/login", callback_path="/callback", logout_path="/logout", on_login=None, after_logout="/", token_auth="client_secret_basic", algorithms=("RS256",), timeout=5)`

Browser login with the OAuth 2.0 authorization code flow and PKCE (S256). Requires the `oauth` extra. Pass `issuer`, or both `authorization_url` and `token_url`, otherwise `TypeError`.

| Parameter                                                    | Description                                                                                                                       |
| ------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------- |
| `client_id`, `client_secret`                                 | Client credentials. Without a secret, the client is public and sends only `client_id`.                                            |
| `issuer`                                                     | Provider issuer. Endpoints are read from its discovery document, and ID tokens are checked against it.                            |
| `metadata_url`                                               | Discovery document URL. Defaults to `<issuer>/.well-known/openid-configuration`.                                                  |
| `authorization_url`, `token_url`, `userinfo_url`, `jwks_url` | Endpoints, overriding the discovery document.                                                                                     |
| `scopes`                                                     | Scopes requested at login.                                                                                                        |
| `redirect_uri`                                               | Callback URL sent to the provider. Defaults to the request's scheme, host, and `root_path` followed by `<prefix><callback_path>`. |
| `prefix`                                                     | Path prefix of the login routes. May be empty.                                                                                    |
| `login_path`, `callback_path`, `logout_path`                 | Paths of the three routes under `prefix`. Each must start with `/`, otherwise `ValueError`.                                       |
| `on_login`                                                   | `on_login(request, claims, tokens)`, sync or async, called at the callback once the provider has vouched for the user. See below. |
| `after_logout`                                               | Where the logout route redirects. A path starting with a single `/` is prefixed with the request's `root_path`.                   |
| `token_auth`                                                 | How the client authenticates to the token endpoint: `client_secret_basic` (HTTP Basic) or `client_secret_post` (form fields).     |
| `algorithms`                                                 | Accepted ID token signing algorithms.                                                                                             |
| `timeout`                                                    | Seconds before a request to the provider fails.                                                                                   |

| Member                        | Description                                                                                                                                                                                                                                                           |
| ----------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `router`                      | A `Router` with the routes below. Include it without a prefix in a router that has `Sessions` middleware.                                                                                                                                                             |
| `required()`                  | Middleware setting `identity` from the session. Without a signed-in user: a `GET` or `HEAD` request whose `Accept` header contains `text/html` gets a 303 redirect to `<root_path><prefix><login_path>?next=<path and query>`; other requests and websockets get 401. |
| `async access_token(request)` | The user's access token, or `None` without one. When the token expires within 30 seconds and a refresh token is stored, it is refreshed first and the session updated.                                                                                                |
| `login_path`                  | `<prefix><login_path>`.                                                                                                                                                                                                                                               |

| Route                            | Behavior                                                                                                                                                                                                                                   |
| -------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `GET <prefix><login_path>?next=` | Stores a new state, nonce, PKCE verifier, and `next` in the session, then 303-redirects to the authorization endpoint. `next` must be a path on this site, including any `root_path`; anything else, or no `next`, becomes `<root_path>/`. |
| `GET <prefix><callback_path>`    | Consumes the stored login attempt, exchanges the code for tokens, and signs the user in, then 303-redirects to `next`.                                                                                                                     |
| `GET <prefix><logout_path>`      | Clears the session and 303-redirects to `after_logout`.                                                                                                                                                                                    |

The callback reads claims from the ID token when `issuer` is set and the token response has an `id_token`: the token is checked as by `OAuthBearer` with the issuer and `client_id` as audience, and its `nonce` must match. Otherwise claims come from the userinfo endpoint, called with the access token.

| Callback condition                                            | Response                                  |
| ------------------------------------------------------------- | ----------------------------------------- |
| `error` parameter from the provider                           | 401 `login failed: <description>`         |
| No stored login attempt, no `code`, or `state` does not match | 400                                       |
| Token endpoint answers 4xx, or without `access_token`         | 401 `token request failed: <description>` |
| ID token invalid or nonce mismatch, or userinfo request fails | 401                                       |
| Provider unreachable or answers 5xx                           | 503                                       |
| `on_login` returns a false value                              | 403 `login refused`                       |

The stored login attempt is removed on every callback, so a callback URL works at most once.

`on_login` receives the request, the claims (from the ID token or the userinfo endpoint), and the token endpoint's response. A sync `on_login` runs where a sync handler would (see [Handlers](handlers.md)). It returns:

- `True` (or another true value that is not an `Identity`) to sign the user in with the provider's subject, granted scopes, and claims;
- an `Identity` to sign the user in with its `subject`, its `scopes`, and its `claims`, or the provider's claims when it has none. The session must be able to store them as JSON;
- a false value to refuse the login with 403.

An `HTTPException` it raises becomes the response.

Session keys used: `login` during a login; afterwards `user` (`sub`, `scopes`, `claims`) and `tokens` (`access_token`, `refresh_token`, `expires_at`). The identity set by `required()` has `scheme="session"`, `subject` from the `sub` claim or else `id`, `scopes` from the token response's `scope` or else the requested scopes, and the claims.

## requires_scopes

`requires_scopes(*scopes, scheme=None)`

Returns middleware that checks `identity.scopes` contains every scope in `scopes`. Without an identity the response is 401. With missing scopes it is 403; when the identity's scheme is `bearer`, the response carries `WWW-Authenticate: Bearer error="insufficient_scope", scope="..."`. Place it after the authentication middleware. When `scheme` is given, the API docs list the scopes as the requirement for that security scheme.

## Identity

`Identity(subject=None, scopes=frozenset(), claims={}, scheme="")`, a frozen dataclass describing who made a request. `subject` identifies the caller, `scopes` holds granted permissions, `claims` holds any extra attributes (for example, token claims), and `scheme` names the authentication method that set it.
