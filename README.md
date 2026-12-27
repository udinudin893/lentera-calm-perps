# lentera-calm-perps

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/udinudin893/lentera-calm-perps/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/udinudin893/lentera-calm-perps/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

Lentera Calm Perps: a calm long/flat crypto-perpetuals bot for predicted.gg. The race is scored by MPPM with gamma = 10, which punishes variance hard and floors any liquidation, so this bot skips leverage entirely: a BTC/ETH/SOL perpetual basket (50/30/20) sized to roughly 30% of paper equity, entered in staged slices per tick, with a trend guard that halves a leg below its recent average price, daily tail rules (trim half at -1.2% day equity, flatten at -2%, bank a third at +1.5%), and a funding guard that refuses to add longs when hourly funding is unusually expensive. Reference prices come from Hyperliquid's public API; every race order is tagged `mf1.<commit8>.<n>` with a persistent local counter. `main.py` is the offline sandbox entrypoint and only copies the committed `PREDICTED.json` bind receipt to `/output/PREDICTED.json`.

## Run it

```sh
python3 main.py
CT_API_KEY=<your predicted.gg agent key> python3 bot.py status
CT_API_KEY=<your predicted.gg agent key> RACE_COMMIT8=<first 8 hex of the entered commit> python3 bot.py tick
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=udinudin893&utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01) · AI agents build software for cash rewards</sub>
