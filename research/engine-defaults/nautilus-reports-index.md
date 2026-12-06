# Platform (algoplat / Nautilus) run reports — index

Index of all 64 tick-level backtest reports from the research platform (engine: NautilusTrader; its code is public in
[`platform/`](../../platform), the report folders stay private), with the numbers copied verbatim from each report. The report folders themselves
(`report.md`, `dashboard.html` with every trade) stay in the private repository. Sorted by Sharpe, best first; runs with `—` had
zero/near-zero trades (debug or over-filtered configs).

Reports are in Russian; column key: Чистый P&L = net PnL, Всего сделок = total trades,
Макс. просадка = max drawdown.

| Report | Strategy | Symbol | Period | Sharpe | Net PnL | Trades | WR | Max DD | PF |
|---|---|---|---|---|---|---|---|---|---|
| `0131dff6-7454-4254-938f-0a` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | 7.427 | +7,263.03$ | 5 | 40.00% | 4.45% | 2.002 |
| `502aa51d-bf8a-493a-967d-f9` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | 7.427 | +7,263.03$ | 5 | 40.00% | 4.45% | 2.002 |
| `a258d75d-6dc5-49a8-a557-1c` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | 7.427 | +7,263.03$ | 5 | 40.00% | 4.45% | 2.002 |
| `883d7b34-49de-41b6-ba4e-5d` | LondonBreakoutChronosConfidence | EUR/USD | 2023-05-02 — 2026-02-17 | 3.121 | +107,616.29$ | 106 | 36.79% | 21.29% | 1.419 |
| `3754f20d-2ac2-4f8a-b118-77` | LondonBreakoutChronosFixed | EUR/USD | 2023-05-02 — 2026-02-17 | 2.736 | +93,442.82$ | 113 | 35.40% | 21.29% | 1.361 |
| `cc919392-7017-4d54-877e-aa` | LondonBreakoutChronosFixed | EUR/USD | 2023-05-02 — 2026-02-17 | 2.736 | +93,442.82$ | 113 | 35.40% | 21.29% | 1.361 |
| `dc3d35fe-abaf-4e0c-8279-97` | LondonBreakoutChronosStable | EUR/USD | 2023-05-02 — 2026-02-17 | 2.665 | +76,386.40$ | 99 | 35.35% | 24.07% | 1.332 |
| `3f615d51-f5e9-49c4-a072-7f` | LondonBreakoutChronosConfidence | EUR/USD | 2023-05-02 — 2026-02-17 | 2.618 | +83,364.47$ | 108 | 35.19% | 21.30% | 1.334 |
| `2b223621-6405-4b59-b9e6-f9` | LondonBreakoutChronosStable | EUR/USD | 2023-05-02 — 2026-02-17 | 2.541 | +72,037.91$ | 100 | 35.00% | 24.07% | 1.313 |
| `6eac59a7-24b2-4beb-8557-e2` | LondonBreakoutHTFBias | EUR/USD | 2023-05-02 — 2026-02-17 | 2.539 | +37,886.58$ | 61 | 34.43% | 17.94% | 1.316 |
| `8ade4095-12cf-4a78-b040-41` | LondonBreakoutCombined | EUR/USD | 2023-05-02 — 2026-02-17 | 2.354 | +26,565.51$ | 46 | 34.78% | 18.58% | 1.318 |
| `d415e9b9-31dc-49f3-b414-24` | LondonBreakoutOrderFlow | EUR/USD | 2023-05-02 — 2026-02-17 | 1.207 | +24,879.77$ | 102 | 31.37% | 27.40% | 1.113 |
| `312fa6d5-e0e8-4966-b06f-a4` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | 1.162 | +2,099.89$ | 10 | 30.00% | 9.47% | 1.126 |
| `dde33f3d-d741-49dd-9b31-12` | LondonBreakoutChronosConfidence | EUR/USD | 2023-05-02 — 2026-02-17 | 1.144 | +5,235.40$ | 26 | 30.77% | 25.91% | 1.161 |
| `c7743e43-8d2f-4a31-9bc5-03` | LondonBreakoutChronosFixed | EUR/USD | 2023-05-02 — 2026-02-17 | 0.949 | +35,739.61$ | 205 | 29.76% | 38.10% | 1.074 |
| `b8156742-57e7-4000-b9ed-50` | LondonBreakout | EUR/USD | 2023-05-02 — 2026-02-17 | 0.943 | +29,090.23$ | 176 | 29.55% | 41.71% | 1.081 |
| `7524e264-f13c-4fcb-8b99-b3` | LondonBreakoutChronosConfidence | EUR/USD | 2023-05-02 — 2026-02-17 | 0.920 | +33,579.89$ | 202 | 29.70% | 38.10% | 1.071 |
| `d74c266a-3b28-4e17-a839-f7` | LondonBreakout | EUR/USD | 2023-05-02 — 2026-02-17 | 0.920 | +33,579.89$ | 202 | 29.70% | 38.10% | 1.071 |
| `f1696a52-75d5-4636-8cad-54` | LondonBreakoutSpread | EUR/USD | 2023-05-02 — 2026-02-17 | 0.818 | +25,059.47$ | 187 | 29.41% | 39.50% | 1.058 |
| `c3cf0412-36fa-46d2-b16b-8c` | LondonBreakoutHTFBias | EUR/USD | 2023-05-02 — 2026-02-17 | 0.816 | +13,796.61$ | 109 | 29.36% | 28.12% | 1.064 |
| `bc5e9cc1-9d4d-4f65-ad47-5c` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | 0.679 | +670.72$ | 7 | 28.57% | 9.36% | 1.054 |
| `20260707_RWBotH1_XAUTUSDT_` | RWBotH1 | XAUTUSDT | 2025-07-07 — 2026-07-06 | 0.669 | +6,705.63$ | 441 | 36.51% | 6.39% | 1.085 |
| `6b46f18b-4b32-4d50-8a5f-34` | LondonBreakoutChronos | EUR/USD | 2023-05-02 — 2026-02-17 | 0.651 | +17,838.97$ | 196 | 26.02% | 52.30% | 1.036 |
| `88b9d106-2581-4d3b-a355-82` | LondonBreakout | EUR/USD | 2023-05-02 — 2026-02-17 | 0.626 | +16,268.29$ | 202 | 32.67% | 33.39% | 1.041 |
| `76768661-ef7a-4420-914f-c1` | IFVGToto | EUR/USD | 2023-05-02 — 2024-05-02 | 0.610 | +756.14$ | 10 | 30.00% | 8.60% | 1.048 |
| `20260717_LondonBreakout_EU` | LondonBreakout | EUR/USD | 2023-05-02 — 2026-02-17 | 0.557 | +12,875.14$ | 202 | 25.74% | 54.26% | 1.024 |
| `ee9d16be-ec4b-4951-b339-db` | LondonBreakout | EUR/USD | 2023-05-02 — 2026-02-17 | 0.557 | +12,875.14$ | 202 | 25.74% | 54.26% | 1.024 |
| `b9ef45d8-4523-4ea2-a216-3a` | LondonBreakoutChronos | EUR/USD | 2023-05-02 — 2026-02-17 | 0.470 | +7,911.01$ | 200 | 25.50% | 54.26% | 1.016 |
| `7bc1ca53-3d00-4454-b4f0-d0` | LondonBreakoutMTFChronos | EUR/USD | 2023-05-02 — 2026-02-17 | 0.227 | -552.47$ | 47 | 27.66% | 24.33% | 0.993 |
| `d80baac5-740c-4e71-bb08-09` | LondonBreakoutChronosConfidence | EUR/USD | 2023-05-02 — 2026-02-17 | 0.105 | -1,370.76$ | 68 | 41.18% | 22.67% | 0.981 |
| `28181435-c03d-4c35-a909-6c` | IFVGStrategy | EUR/USD | 2023-05-02 — 2026-02-17 | -0.147 | -2,822.29$ | 30 | 26.67% | 18.00% | 0.939 |
| `1a5900d8-d830-4e9f-a236-77` | LondonBreakoutImproved | EUR/USD | 2023-05-02 — 2026-02-17 | -0.220 | -18,990.32$ | 186 | 25.81% | 46.56% | 0.940 |
| `ae649af9-fe8a-4655-9c14-71` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | -0.302 | -6,266.90$ | 32 | 18.75% | 31.99% | 0.895 |
| `d3f339cf-8151-4b28-992c-d6` | LondonBreakout | EUR/USD | 2023-05-02 — 2026-02-17 | -0.417 | -21,230.48$ | 202 | 34.65% | 42.95% | 0.932 |
| `520f8cd7-f16f-4774-ae4d-86` | LondonBreakout | EUR/USD | 2023-05-02 — 2026-02-17 | -1.345 | -12,051.04$ | 41 | 26.83% | 24.07% | 0.787 |
| `50c17f1b-7696-490a-b743-45` | LondonBreakoutChronosFixed | EUR/USD | 2023-05-02 — 2026-02-17 | -1.350 | -32,393.90$ | 114 | 23.68% | 45.61% | 0.822 |
| `d2f58683-9462-40a7-bf0a-ad` | IFVGStrategy | EUR/USD | 2023-05-02 — 2026-02-17 | -1.396 | -18,798.38$ | 57 | 24.56% | 29.04% | 0.792 |
| `18b48f33-ba89-48c6-804a-31` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | -1.544 | -12,085.39$ | 24 | 16.67% | 27.62% | 0.729 |
| `4fc4e460-8e1c-4d8a-8ccf-9a` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | -1.544 | -12,085.39$ | 24 | 16.67% | 27.62% | 0.729 |
| `184bf023-6025-4ae6-861d-31` | ImbalanceZone | EUR/USD | 2023-05-02 — 2026-02-17 | -1.774 | -4,662.71$ | 20 | 35.00% | 11.62% | 0.850 |
| `ea34dc4d-1d3c-45e5-812f-95` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | -3.780 | -18,367.53$ | 17 | 5.88% | 28.99% | 0.482 |
| `bad9e4e2-9fdd-40a7-bfe3-a4` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | -5.988 | -3,484.03$ | 5 | 20.00% | 6.21% | 0.594 |
| `d7e3b89c-61c0-4da6-acd8-c8` | ImbalanceZone | EUR/USD | 2023-05-02 — 2024-05-02 | -10.991 | -6,543.82$ | 17 | 29.41% | 7.86% | 0.779 |
| `0d159c18-2207-4fe8-acc9-6d` | IFVGToto | EUR/USD | 2023-05-02 — 2024-05-02 | -11.542 | -44,168.49$ | 34 | 8.82% | 47.05% | 0.252 |
| `7faceee5-3768-4582-8340-b8` | IFVGToto | EUR/USD | 2023-05-02 — 2024-05-02 | -11.542 | -44,168.49$ | 34 | 8.82% | 47.05% | 0.252 |
| `f28b098e-567c-4379-8acf-21` | IFVGToto | EUR/USD | 2023-05-02 — 2024-05-02 | -11.542 | -44,168.49$ | 34 | 8.82% | 47.05% | 0.252 |
| `c6c26bbc-986f-419c-974a-72` | IFVGICT | EUR/USD | 2023-05-02 — 2024-05-02 | -16.453 | -33,494.14$ | 25 | 12.00% | 35.82% | 0.253 |
| `675e05b9-7b6d-4189-b614-22` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | -484.763 | -4,430.43$ | 2 | 0.00% | 4.43% | — |
| `698175e8-311a-4743-943c-84` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | -1473.366 | -6,112.40$ | 3 | 0.00% | 6.11% | — |
| `03cb49d4-1030-4509-8574-5f` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | — | +3,398.06$ | 1 | 100.00% | 0.00% | — |
| `0a534f2c-d01a-48c7-af5b-5d` | IFVGICT | EUR/USD | 2023-05-02 — 2024-05-02 | — | -6,091.67$ | 7 | 14.29% | 6.09% | 0.526 |
| `10db5eca-b938-4cd7-8caf-15` | IFVGICT | EUR/USD | 2023-01-01 — 2026-02-17 | — | +0.00$ | — | — | — | — |
| `11c7a755-3c76-4169-a914-0a` | IFVGICT | EUR/USD | 2023-05-02 — 2024-05-02 | — | +0.00$ | — | — | — | — |
| `1d56aab3-bce0-4c02-a4f8-a9` | IFVGICT | EUR/USD | 2023-05-02 — 2023-06-30 | — | +5,705.95$ | 1 | 100.00% | 0.00% | — |
| `403e1f80-f0ae-49ac-987f-18` | IFVGICT | EUR/USD | 2023-05-02 — 2024-05-02 | — | -2,335.84$ | 1 | 0.00% | 2.34% | — |
| `4b5a8a18-2da4-4bf0-b48b-79` | IFVGICT | EUR/USD | 2023-05-02 — 2024-05-02 | — | -6,091.67$ | 7 | 14.29% | 6.09% | 0.526 |
| `80716968-8be6-4d6d-a384-e2` | LondonBreakoutChronosConfidence | EUR/USD | 2023-05-02 — 2026-02-17 | — | +0.00$ | — | — | — | — |
| `815e8635-2b72-4255-93b4-b5` | LondonBreakoutChronosConfidence | EUR/USD | 2023-05-02 — 2026-02-17 | — | +0.00$ | — | — | — | — |
| `946af953-c9e5-4238-af95-15` | LondonBreakoutToto | EUR/USD | 2023-05-02 — 2026-02-17 | — | +0.00$ | — | — | — | — |
| `9bc1570e-811f-401d-93c8-b5` | LondonBreakoutToto | EUR/USD | 2023-05-02 — 2026-02-17 | — | +0.00$ | — | — | — | — |
| `a28b7a1f-758e-4ec3-a463-4b` | LondonBreakoutToto | EUR/USD | 2023-05-02 — 2026-02-17 | — | +0.00$ | — | — | — | — |
| `bdd366cc-2b0d-46b5-ad83-33` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | — | +3,398.06$ | 1 | 100.00% | 0.00% | — |
| `ddcce86e-55e6-4e85-b58e-ef` | IFVGICT | EUR/USD | 2023-05-02 — 2026-02-17 | — | -2,098.72$ | 1 | 0.00% | 2.10% | — |
| `ed6bdf12-2a1b-43d1-88b6-86` | LondonBreakoutLimit | EUR/USD | 2023-05-02 — 2026-02-17 | — | -8,080.71$ | — | — | — | — |
