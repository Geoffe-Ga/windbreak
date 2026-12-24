# How big the bets are

SPEC §1.3 sets the limits: how much of the pocket one bet can use, and how much
bets that depend on the same thing can use together. The fee counts toward both.
Under those limits, the bot bets a tenth of what the Kelly rule would.

Each cell is how many contracts it buys and the most they can cost with the fee.
"10 points better" means the chance, after blending the AI's answer with the
price, is 10 points above the price. A NO bet is sized the same way at NO's
price.

## $100 in the pocket

<!-- sizes at $100 -->

| Price | 5 points better | 10 points better | 20 points better |
| --- | --- | --- | --- |
| 10¢ | 4 for $0.43 | 10 for $1.07 | 21 for $2.24 |
| 25¢ | 1 for $0.27 | 4 for $1.06 | 9 for $2.37 |
| 50¢ | 1 for $0.52 | 3 for $1.56 | 7 for $3.63 |
| 75¢ | 1 for $0.77 | 4 for $3.06 | 6 for $4.58 |
| 90¢ | 4 for $3.63 | can't happen | can't happen |

<!-- end -->

## $200 in the pocket

<!-- sizes at $200 -->

| Price | 5 points better | 10 points better | 20 points better |
| --- | --- | --- | --- |
| 10¢ | 8 for $0.86 | 20 for $2.13 | 42 for $4.47 |
| 25¢ | 3 for $0.79 | 8 for $2.11 | 19 for $5.00 |
| 50¢ | 2 for $1.04 | 6 for $3.11 | 14 for $7.25 |
| 75¢ | 3 for $2.29 | 8 for $6.11 | 13 for $9.93 |
| 90¢ | 8 for $7.26 | can't happen | can't happen |

<!-- end -->

## $600 in the pocket

<!-- sizes at $600 -->

| Price | 5 points better | 10 points better | 20 points better |
| --- | --- | --- | --- |
| 10¢ | 26 for $2.77 | 60 for $6.38 | 126 for $13.40 |
| 25¢ | 9 for $2.37 | 25 for $6.58 | 57 for $15.00 |
| 50¢ | 7 for $3.63 | 19 for $9.84 | 43 for $22.26 |
| 75¢ | 9 for $6.87 | 25 for $19.08 | 39 for $29.77 |
| 90¢ | 26 for $23.57 | can't happen | can't happen |

<!-- end -->

## $1,300 in the pocket

<!-- sizes at $1,300 -->

| Price | 5 points better | 10 points better | 20 points better |
| --- | --- | --- | --- |
| 10¢ | 57 for $6.06 | 130 for $13.82 | 274 for $29.13 |
| 25¢ | 20 for $5.27 | 55 for $14.48 | 124 for $32.63 |
| 50¢ | 15 for $7.77 | 41 for $21.22 | 93 for $48.13 |
| 75¢ | 20 for $15.27 | 55 for $41.98 | 85 for $64.87 |
| 90¢ | 57 for $51.66 | can't happen | can't happen |

<!-- end -->

## When there's no bet

- The price is under 10¢, where buyers have done worst, or over 95¢.
- The edge left after the fee is under 3 points. So the expected gain is always
  more than the fee.
- Less than one whole contract fits.

## The other sizing rule

[Gu et al., 2026](https://arxiv.org/abs/2607.06166) found that Kelly was the least
steady of the rules they tried and did better buying contracts in proportion to
the edge, whatever the price.

Here is the same money spread over the same bets at $200. The first number is
contracts under today's rule and the second is under theirs.

<!-- the two rules at $200 -->

| Price | 5 points better | 10 points better | 20 points better |
| --- | --- | --- | --- |
| 10¢ | 8 or 4 | 20 or 8 | 42 or 17 |
| 25¢ | 3 or 4 | 8 or 8 | 19 or 17 |
| 50¢ | 2 or 4 | 6 or 8 | 14 or 17 |
| 75¢ | 3 or 4 | 8 or 8 | 13 or 17 |
| 90¢ | 8 or 4 | can't happen | can't happen |

<!-- end -->

They mostly agree around 50¢. Today's rule buys more contracts at the cheap and
dear ends for the same edge, and theirs moves that money to the middle.

**We can't say yet which is better for us.** That takes forecasts with known
results, and the only ten recorded so far are made up for testing. Neither rule
would bet on any of them, because no edge is left after the fee. Their own live
test was one $200 account for about a month, with most of the gain still on
paper, and they say not to read it as advice.

So nothing changes for now. The limits do most of the work at these sizes, and
both rules stay under them.
