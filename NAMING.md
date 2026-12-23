# Naming rules

Same spirit as evalkit's NAMING.md: a name says what the thing is, for someone who never saw the history.

- Lowercase ASCII. `-` between words in config, stream and suite names; `_` inside game and route names.
- Name the content, not the history: no `v2`, `new`, `final`, `test2`, run tags like `1217`. A date is fine only when
  it is the content.
- **Games**: the title in snake case, `games/<game>.yaml`: `cyberpunk_2077`, `horizon_zero_dawn`,
  `assassins_creed_mirage`.
- **Scenarios**: `<game>.<route>` in `scenarios/<game>/<route>/`. `builtin_benchmark` for the game's own benchmark;
  otherwise name the place and what happens there (`meridian_idle_camera`).
- **Configs**: `<game>-<what differs>`: `horizon-zero-dawn-dlaa-cap60`, `cyberpunk-2077-rt-ultra-dlss-auto-cap60`.
  Every config starts with its game's name with `-` for `_`.
- **Streams**: `no-stream`, or `moonlight-<client>-<resolution>-<bitrate>`: `moonlight-5pro-1600p-35mbit`. A stream
  that is not 60 fps says so before the bitrate: `moonlight-5pro-1600p-120fps-80mbit`.
- **Machines** (`[machine] name` in site.toml) and **clients**: kebab-case, after the device: `desktop`,
  `legion-5pro`. A machine keeps its name: its runs and its database carry it.
- **Suites**: what they measure: `stream-check`, `stream-cost`.
- **Presets** (a game's whole settings file): `presets/<game>/<what it sets>.<ext>`, kebab-case, the same words as
  the config that uses it: `presets/cyberpunk_2077/rt-ultra-dlss-auto-cap60.json`. Not the old tags (`QhU`).
- **Readout reference images**: `readouts/<game>/<what they show>.png`, kebab-case: `readouts/horizon_zero_dawn/dlss-310-2560x1600.png`.
- Every scenario has a `title`; every game, config, stream and suite a `description`.
