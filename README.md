# UNO Q Check-in Arm

An Arduino UNO Q and a TinkerKit Braccio turn a Luma ticket scanner into a staffed check-in station. The arm dances between guests and parks while a fixed USB camera scans a ticket. Modulino Pixels and Buzzer signal a new check-in or a duplicate.

[Set up the station](SETUP.md) with a Luma event-manager login. No API key is required. Motion stays disabled until you calibrate the arm.

## Try it offline

Run from the project root with uv. No hardware or credentials required. For the board, use [the station setup](SETUP.md).

```sh
uv sync --locked
env -u USE_BRIDGE uv run --locked python python/main.py --demo
```

[MIT license](LICENSE) · [Arduino RPClite fixture](tests/fixtures/rpclite-0.3.1-server.h) under MPL 2.0
