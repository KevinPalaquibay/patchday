# Fixtures

Put **real** API responses here. The mock prefers these over synthetic data.

| File | Get it with |
|---|---|
| `bridge_<lowercase player name>.json` | `curl "https://api.apexlegendsstatus.com/bridge?auth=$APEX_API_KEY&player=<name>&platform=PC"` |
| `predator.json` | `curl "https://api.apexlegendsstatus.com/predator?auth=$APEX_API_KEY"` |
| `maprotation.json` | `curl "https://api.apexlegendsstatus.com/maprotation?auth=$APEX_API_KEY&version=2"` |
| `servers.json` | `curl "https://api.apexlegendsstatus.com/servers?auth=$APEX_API_KEY"` |

`make fixtures` does all of this for the players in `players.yaml`.

Then run `make test`: the ingest parser tests run against every file here, so
if the real API's field names differ from what the code expects, a test fails
and points at the field.
