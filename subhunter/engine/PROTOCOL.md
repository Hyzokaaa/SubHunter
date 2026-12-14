# SubHunter engine protocol (version 1)

`subhunter-engine` searches, downloads and re-times subtitles for another
program. It has no user interface: the client starts it as a child process and
talks to it over **JSON-RPC 2.0**, one JSON message per line (UTF-8, `\n`), on
the engine's **stdin** (client → engine) and **stdout** (engine → client).
stderr carries free-form logs and is not part of the protocol.

The protocol is deliberately generic: any program can use it, and nothing in it
is specific to one client.

## Running

- Packaged: `subhunter-engine` (one-folder build per OS).
- From source: `python -m subhunter.engine`.

The engine exits when it receives `shutdown` or when its stdin is closed.
It keeps its logs and caches in `~/.subhunter`, or in `SUBHUNTER_DATA_DIR`
when the client sets that variable (recommended: a folder of the client's
own, which also works inside sandboxes).
Credentials (provider usernames, passwords, API keys) are only ever sent in
`initialize` over stdin — never on the command line or in environment
variables, where other processes could read them.

## Session

1. The client sends `initialize`. Every other method except `ping` fails with
   `-32002` until it succeeds.
2. The client calls methods; the engine answers each request and sends
   notifications for long-running work (searches, syncs).
3. The client sends `shutdown` (or closes stdin).

Requests may be sent without waiting for earlier answers; responses carry the
request `id`. Ids returned by a method (`searchId`, `syncId`) are always sent
before any notification that mentions them.

## Methods

### `initialize`

| param | type | |
|---|---|---|
| `protocolVersion` | int | required, `1` |
| `client` | string | optional, for the engine's log |
| `languages` | string[] | ISO 639-2/B codes, default `["spa"]` |
| `providers` | string[] | providers to use; default: the engine's defaults |
| `providerConfigs` | object | `{provider: {field: value}}` (credentials, options) |
| `timeoutMs` | int | per-provider search time limit, default 8000 |

Result: `{protocolVersion, engineVersion, providers, capabilities: {sync, audioSync}}`.
`sync` is false when ffmpeg/ffprobe are missing; `audioSync` also needs alass.
An unsupported version fails with `-32003` and `data: {supported: [1]}`.

### `ping`
Result `{}`. Works before `initialize`; meant for liveness checks.

### `providers.list`
Result: `{providers: [{name, label, description, fields, needsConfig, languages, default}]}`.
`fields` are the configuration keys a provider accepts (e.g. `username`,
`password`); `needsConfig` means it does not work without them.

### `search.start`

| param | type | |
|---|---|---|
| `path` | string | required, the video file |
| `languages` | string[] | default: from `initialize` |
| `providers` | string[] | default: from `initialize` |
| `timeoutMs` | int | default: from `initialize` |

Result: `{searchId}`. Then, for every provider, a `search.providerStatus`
notification with state `searching`; as each provider answers, a
`search.result` (if it found anything) and a final `search.providerStatus`;
at the end, one `search.done`.

### `download`

| param | type | |
|---|---|---|
| `resultId` | string | required, from `search.result` |
| `directory` | string | required, where to write the file |
| `videoPath` | string | optional; the file is named after it |

Result: `{path, format, language}`. The file is
`<video name>.<language><extension>` (e.g. `Show S01E01.spa.srt`), written
atomically. Results of a search stay downloadable while it is one of the last
four searches.

### `sync.start`

| param | type | |
|---|---|---|
| `videoPath` | string | required |
| `subtitlePath` | string | required |
| `outputPath` | string | default: overwrite `subtitlePath` |
| `useAudio` | bool | allow audio alignment (alass), default true |

Result: `{syncId}`, then `sync.progress` and one `sync.done`. The engine
aligns the subtitle to a text track already in the video if there is one, and
otherwise to the audio.

### `cancel`
Param `{id}` (a `searchId`). Providers still running are reported as
`cancelled` and `search.done` has `cancelled: true`. Result `{}`.

### `shutdown`
Result `{}`; the engine exits after answering.

## Notifications

| method | params |
|---|---|
| `search.providerStatus` | `{searchId, provider, state, count?, error?}` — state: `searching`, `done` (with `count`), `failed` (with `error`), `timeout`, `cancelled` |
| `search.result` | `{searchId, results: [{id, provider, score, name, language, matchedBy, hearingImpaired, format}]}` — `score` 0–100; `matchedBy`: `hash` (exact file), `release` or `title`; results of one provider come best first; duplicates across providers are sent once |
| `search.done` | `{searchId, total, cancelled, error?}` |
| `sync.progress` | `{syncId, stage}` |
| `sync.done` | `{syncId, result, path?, error?}` — result: `synced`, `inSync` (already right, file untouched) or `failed` |

## Errors

Standard JSON-RPC codes (`-32700` parse error, `-32600` invalid request,
`-32601` unknown method, `-32602` invalid params, `-32603` internal error) and:

| code | meaning |
|---|---|
| `-32002` | not initialized |
| `-32003` | unsupported protocol version |
| `-32004` | not found (file, result, search) |
| `-32005` | the operation failed (e.g. a provider refused the download); `message` says why |

## Example

```
→ {"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":1,"languages":["spa"]}}
← {"jsonrpc":"2.0","id":1,"result":{"protocolVersion":1,"engineVersion":"1.6.1","providers":["opensubtitlescom", …],"capabilities":{"sync":true,"audioSync":false}}}
→ {"jsonrpc":"2.0","id":2,"method":"search.start","params":{"path":"/videos/Show S01E01.mkv"}}
← {"jsonrpc":"2.0","id":2,"result":{"searchId":"s1"}}
← {"jsonrpc":"2.0","method":"search.providerStatus","params":{"searchId":"s1","provider":"opensubtitlescom","state":"searching"}}
← {"jsonrpc":"2.0","method":"search.result","params":{"searchId":"s1","results":[{"id":"s1:1","provider":"opensubtitlescom","score":100,"name":"Show.S01E01.1080p.WEB","language":"spa","matchedBy":"hash","hearingImpaired":false,"format":"srt"}]}}
← {"jsonrpc":"2.0","method":"search.providerStatus","params":{"searchId":"s1","provider":"opensubtitlescom","state":"done","count":1}}
← {"jsonrpc":"2.0","method":"search.done","params":{"searchId":"s1","total":1,"cancelled":false}}
→ {"jsonrpc":"2.0","id":3,"method":"download","params":{"resultId":"s1:1","directory":"/tmp/subs","videoPath":"/videos/Show S01E01.mkv"}}
← {"jsonrpc":"2.0","id":3,"result":{"path":"/tmp/subs/Show S01E01.spa.srt","format":"srt","language":"spa"}}
```

## Testing a client

With `SUBHUNTER_ENGINE_FAKE=1` the engine uses offline, deterministic
providers (`fake_fast`, `fake_slow`, `fake_broken`, `fake_hang`, `fake_dup`)
instead of real ones. `tests/test_engine_contract.py` is the reference suite;
`SUBHUNTER_ENGINE_EXE=<path>` runs it against a packaged engine.
