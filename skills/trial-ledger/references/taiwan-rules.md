# Taiwan market rules used by the fill check

Every page below was opened on **2026-12-24**. Rules change: check the official page before relying on a value. In
code (`scripts/trial_ledger/markets.py`) a date without a confirmed value raises an error instead of a guess.

## Stock tick sizes (common stocks)

| Price (NT$) | 2005-03-01 to 2027-07-04 | from 2027-07-05 |
|---|---|---|
| below 10 | 0.01 | 0.01 |
| 10 to below 50 | 0.05 | 0.05 |
| 50 to below 100 | 0.1 | 0.1 |
| 100 to below 500 | 0.5 | 0.5 |
| 500 to below 1,000 | 1 | 1 |
| 1,000 and above | **5** | **1** |

- Table from 2005-03-01: [TWSE notice (PDF)](https://www.twse.com.tw/downloads/zh/trading/introduce/introduce004.pdf)
- Change on 2027-07-05: [TWSE press release of 2026-11-18 (PDF)](https://www.twse.com.tw/staticFiles/news/news/tsecnews/8a8216d6a19afd9c01a1edd070c8053b.pdf)
  and [TWSE Operating Rules, Article 62](https://twse-regulation.twse.com.tw/TW/law/DOC01.aspx?FLCODE=FL007304&FLNO=62)
  (this page already shows the new text, with its start date in the header)
- TPEx stocks use the same table today: [TPEx trading system](https://www.tpex.org.tw/web/stock/trading/information/main_board.php).
  **No official TPEx page was found for the 2027 change**, so treat it as confirmed for TWSE-listed stocks only.

## Daily price limit

| Value | From | Source |
|---|---|---|
| 10% above and below the opening reference price | 2015-06-01 | [TWSE Operating Rules, Article 63](https://twse-regulation.twse.com.tw/TW/law/DOC01.aspx?FLCODE=FL007304&FLNO=63); start date: [TWSE trading mechanism](https://www.twse.com.tw/en/page/products/trading/introduce.html) |

Limit prices are rounded inwards to the legal tick; the tests use TWSE's own example (reference 40.60, limits 44.65 and
36.55, from [this page](https://www.twse.com.tw/zh/products/system/trading.html)).

What the fill check does not know:

- It uses the previous day's last close as the reference price. On ex-dividend and ex-rights days the official
  reference price is different, so a locked bar can be missed on those days.
- New listings have no limit on their first five trading days.
- It flags a bar as locked only if its high, low and limit price are all equal.

## Costs

| Item | Value | Dates | Source |
|---|---|---|---|
| Broker commission, each side | 0.1425% | from 2000-07-01 | [TWSE Operating Rules, Article 94](https://twse-regulation.twse.com.tw/TW/law/DOC01.aspx?FLCODE=FL007304&FLNO=94); history: [TWSE 60th anniversary book](https://www.twse.com.tw/staticFiles/product/publication/twse60/html/293/) |
| Securities transaction tax, shares, seller | 0.3% | from 1993-02-01 (see note) | [Securities Transaction Tax Act, Article 2](https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=G0340078) |
| Same, day trades in listed shares | 0.15% | 2017-04-28 to **2027-12-31** | [the same Act, Article 2-2](https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=G0340078); [Ministry of Finance notice](https://www.dot.gov.tw/singlehtml/ch26?cntId=fde9d7d1546d4df8a4db96bf23e2f57c) |
| Same, stock ETFs, seller | 0.1% | from 1993-02-01 (see note) | [the same Act, Article 2](https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=G0340078); [TWSE ETF rules](https://www.twse.com.tw/zh/products/securities/etf/overview/rules.html) |
| Futures transaction tax, stock-index futures, buyer and seller | 0.002% of contract value | from 2019-01-01 | [TAIFEX fee table](https://www.taifex.com.tw/cht/4/feeSchedules); start date: [TAIFEX press release (PDF)](https://www.taifex.com.tw/file/taifex/CHINESE/11/attach/%E6%96%B0%E8%81%9E%E7%A8%BF1080115.pdf) |

- **The 0.1425% commission is not a hard ceiling.** It was one from 2000-07-01. Since 2008-02-12 a broker may charge
  more if it tells the client before the order. Many brokers charge less.
- **Note on 1993-02-01:** Article 2 was last amended by the order of 1993-01-30
  ([history of the Act](https://law.moj.gov.tw/LawClass/LawHistory.aspx?pcode=G0340078)). The start date is worked out
  as the third day of that order, the same way the Ministry of Finance dates its 2025 amendment.

## Index futures: value of one index point

| Contract | NT$ per point | Listed | Source |
|---|---|---|---|
| TX (TAIEX futures) | 200 | 1998-07-21 | [TAIFEX](https://www.taifex.com.tw/cht/2/tX) |
| MTX (mini TAIEX futures) | 50 | 2001-04-09 | [TAIFEX](https://www.taifex.com.tw/cht/2/mTX) |
| TMF (micro TAIEX futures) | 10 | 2024-07-29 | [TAIFEX](https://www.taifex.com.tw/cht/2/tMF); [press release (PDF)](https://www.taifex.com.tw/file/taifex/eng/eng11/Micro%20TAIEX%20Futures_press%20release_final.pdf) |

The multipliers are those on the contract pages on 2026-12-24. No page was found that says whether the TX and MTX
multipliers were ever different. Listing dates of TX and MTX:
[TAIFEX market report 2011 (PDF)](https://www.taifex.com.tw/chinese/10/report.pdf).

## Left out because it could not be confirmed

- Tick sizes before 2005-03-01 and daily limits before 2015-06-01.
- The TPEx start date of the NT$1 tick for prices of NT$1,000 and above.
- Any extension of the day-trade tax rate after 2027-12-31.
- ETF ticks: they differ from the stock table, and no effective date was found. Do not run `--market tw-stock` on ETFs.
