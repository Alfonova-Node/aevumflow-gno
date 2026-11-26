# AevumFlow

**Trustless invoice escrow for Gno.land** — a Gno realm plus a gasless relayer that lets freelancers and clients settle invoices without either side trusting the other, and without the payer needing to think about gas.

Live on the **onyx-1** testnet:

```
gno.land/r/g1whjsq53u7nlpzp3lqx8pugma4jad5u6n6wz5rm/aevumflow
```

- gnoweb: https://onyx.testnets.gno.land/r/g1whjsq53u7nlpzp3lqx8pugma4jad5u6n6wz5rm/aevumflow
- E2E proven on-chain: invoice #1 `400000ugnot` → Funded → **Settled** (1% fee),
  invoice #2 `250000ugnot` → Funded → deadline passed → **Refunded**.

```
| id | amount      | status   | memo                  |
| 1  | 400000ugnot | Settled  | logo design for tavern|
| 2  | 250000ugnot | Refunded | refund path demo      |
```

## The problem

Invoice payments today run on trust:

- The client can claim "I never received the work" and refuse to pay.
- The freelancer can take the money and disappear before delivering.
- Escrow services are companies you have to trust — and they take a cut.

## The design

AevumFlow moves the entire guarantee into a Gno realm. Money is never held by
anyone but the chain itself.

```
             CreateInvoice              Fund (ugnot attached)
  issuer ────────────────────▶ escrow ◀──────────────── payer
                                     │
                        Settle ◀─────┴─────▶ Refund
                  (to issuer, 1% fee)     (back to payer)
```

**Lifecycle — four transitions, all enforced on-chain:**

1. **CreateInvoice(amount, memo, deliverInSec)** — the issuer opens an invoice.
   The caller becomes the issuer. `deliverInSec` sets the deadline.
2. **Fund(id)** — the payer attaches *exactly* `amount` ugnot through the
   transaction's `send` envelope. The coins land in the realm's own balance;
   no custodian exists. The invoice is now `Funded`.
3. **Settle(id)** — releases the escrow to the issuer minus a 1% protocol fee
   (`FeeBps = 100`). Before the deadline only the issuer may settle; after the
   deadline *anyone* may finalize — trustless completion.
4. **Refund(id)** — if the issuer never delivered, anyone may refund after
   `deliverBy`, and the payer gets every ugnot back.

The escrowed coins can only leave the realm through `Settle` or `Refund` —
both gated by `banker.BankerTypeRealmSend`, the realm-scoped banker that
cannot be forged from outside.

## Why Gno

- **Realms are the escrow.** `unsafe.OriginSend()` binds the funding to the
  exact transaction that carried the coins; there is no "please deposit"
  step a user can get wrong.
- **Deterministic time.** `time.Now()` is block time — deadlines are consensus
  facts, not server clocks.
- **Filetests as specs.** The five filetests in the package directory are the
  executable specification of the lifecycle (`z_0` … `z_4`), including
  time-travel via `testing.SkipHeights`.

## The relayer

`relayer/relayer.py` is a small HTTP agent that makes the flow **gasless for
end users**. It holds one funded agent key and executes realm calls on behalf
of API callers; read-only views cost nothing and hit the chain directly.

| Endpoint | Realm call | Who pays gas |
|---|---|---|
| `POST /invoice` `{amount, memo, deliver_in_sec}` | `CreateInvoice` | relayer |
| `POST /invoice/<id>/fund` | `Fund` (+ send envelope) | relayer |
| `POST /invoice/<id>/settle` | `Settle` | relayer |
| `POST /invoice/<id>/refund` | `Refund` | relayer |
| `GET /invoice/<id>` | `GetInvoice(id)` | nobody (query) |
| `GET /invoices` | `Render("")` | nobody (query) |
| `GET /health` | — | — |

```sh
GNOKEY_PASS=... python3 relayer/relayer.py --port 8810

curl -X POST localhost:8810/invoice \
     -d '{"amount": 400000, "memo": "logo design", "deliver_in_sec": 3600}'
# {"ok": true, "invoice_id": 1}

curl -X POST localhost:8810/invoice/1/fund
curl -X POST localhost:8810/invoice/1/settle
curl localhost:8810/invoice/1
```

Broadcasts are serialized through a lock (gnokey reads the account sequence at
sign time), the passphrase is read from the environment and never logged, and
every error surfaces as JSON.

## Repository layout

```
aevumflow/
  aevumflow.gno            the realm — 232 lines, self-contained
  gnomod.toml              module manifest
  z_0_lifecycle_filetest.gno    create -> fund -> settle, balance assertions
  z_1_refund_filetest.gno       full refund path after time-travel
  z_2_wrongamount_filetest.gno  fund with wrong amount is rejected
  z_3_payersettle_filetest.gno  non-issuer cannot settle before deadline
  z_4_earlyrefund_filetest.gno  refund before deadline is rejected
relayer/
  relayer.py               gasless agent + HTTP API (stdlib-only Python)
gnowork.toml               workspace marker
```

## Running the tests

```sh
cd aevumflow && gno test .
# ok . 2.0s  — 5/5 filetests pass
```

The filetests use the chain's testing stdlib to simulate the full economy:
`testing.IssueCoins` credits the escrow, `testing.SetOriginSend` replays the
send envelope, and `testing.SkipHeights(100)` jumps 500 seconds of block time
(5 s/block) to exercise the refund path.

## Direct (no relayer)

Anyone can drive the realm with gnokey alone:

```sh
# issue
gnokey maketx call -pkgpath gno.land/r/g1whjsq…/aevumflow \
  -func CreateInvoice -args 400000 -args "logo design" -args 3600 \
  -gas-fee 1000000ugnot -gas-wanted 8000000 -broadcast \
  --chainid onyx-1 --remote https://rpc.onyx.testnets.gno.land:443 mykey

# fund (the -send flag attaches the escrow coins)
gnokey maketx call -pkgpath gno.land/r/g1whjsq…/aevumflow \
  -func Fund -args 1 -send 400000ugnot \
  -gas-fee 1000000ugnot -gas-wanted 8000000 -broadcast \
  --chainid onyx-1 --remote https://rpc.onyx.testnets.gno.land:443 mykey
```

## Status

- Realm deployed to onyx-1 (testnet), tx height 1,428,938.
- 5/5 filetests pass under gno v1.8.0.
- Relayer implemented; E2E demo recorded on testnet.

License: MIT.
