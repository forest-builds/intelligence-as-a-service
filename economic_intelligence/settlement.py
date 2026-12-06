"""Settlement backends: one escrow-style interface, two implementations.

    authorize(task_id, payee, amount_usd, idem_key) -> Authorization   (hold funds)
    capture(auth, amount_usd)                       -> Capture         (pay the payee)
    void(auth)                                      -> Authorization   (release the hold)
    refund(capture)                                 -> Refund          (return captured funds)

Every operation is idempotent: repeating a call with the same arguments returns the
original result and never moves money twice.

LedgerSettlement  maps the interface onto the simulated double-entry `Ledger`
                  (authorize=reserve, capture=settle (+release of the remainder),
                  void=release, refund=refund). This is what experiments use.

X402Settlement    a TESTNET-ONLY adapter skeleton that builds x402 v2-shaped
                  PaymentRequirements / PaymentPayload dicts and hands them to an
                  injected `transport` (facilitator /verify and /settle, plus the
                  captureAuthorizer's capture/void/refund for authCapture). It never
                  opens a network connection itself, refuses to construct for any
                  network not on a short testnet allowlist, and requires an explicit
                  per-run spend cap. Tests use a fake transport.

Sources read (read-only fork https://github.com/forest-builds/x402):
  specs/x402-specification-v2.md        sec. 5.1.2 PaymentRequirements {scheme, network,
                                        amount, asset, payTo, maxTimeoutSeconds, extra};
                                        5.2 PaymentPayload {x402Version, resource, accepted,
                                        payload, extensions}; 5.3 SettleResponse {success,
                                        errorReason, payer, transaction, network, amount};
                                        7.1/7.2 POST /verify, /settle; 11.1 networks
                                        (eip155:84532 Base Sepolia, eip155:43113 Avalanche Fuji)
  specs/schemes/exact/scheme_exact_evm.md + v2 sec. 5.2.2: exact EVM payload
                                        {signature, authorization{from,to,value,validAfter,
                                        validBefore,nonce}}
  specs/schemes/authCapture/scheme_authCapture.md and scheme_authCapture_evm.md:
                                        two-phase AUTHORIZE -> CAPTURE / VOID -> (REFUND);
                                        extra {name, version, captureAuthorizer,
                                        captureDeadline, refundDeadline, feeRecipient,
                                        minFeeBps, maxFeeBps, autoCapture,
                                        assetTransferMethod}; payload adds `salt`, and the
                                        EIP-3009 `to` is the token collector, not payTo.
  python/x402/mechanisms/evm/constants.py ("eip155:84532" default asset USDC
                                        0x036CbD53842c5426634e7929541eC2318f3dCF7e, 6 decimals)
  python/x402/mechanisms/evm/v1/constants.py (legacy names base-sepolia -> 84532,
                                        avalanche-fuji -> 43113)

What x402 does NOT guarantee
----------------------------
x402 settles a *payment*. A facilitator checks that a payment authorization is valid
(signature, amount, network, deadlines, balance). It does not check that the resource
was delivered, that it is correct, or that it is fit for purpose. With `exact`, funds
move before or as the resource is served and there is no built-in way to get them back
(scheme_authCapture.md, "Relationship to exact"). `authCapture` adds escrow, so a buyer
can withhold capture or void, and it adds refunds within a deadline. Deciding *whether*
to capture is still up to the captureAuthorizer; in this repo that decision comes from
our own verifier. Disputes, seller identity, and output quality are outside x402.
"""
from __future__ import annotations

import hashlib
import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol, runtime_checkable

from .contracts import LedgerEntry
from .ledger import Ledger, LedgerError, to_micros


class SettlementError(Exception):
    pass


@dataclass
class Authorization:
    auth_id: str
    task_id: str
    payee: str
    amount_usd: float
    idem_key: str
    status: str = "authorized"            # authorized | captured | voided
    ref: Any = None                        # backend-specific (reservation, x402 payload, ...)


@dataclass
class Capture:
    capture_id: str
    auth: Authorization
    amount_usd: float
    ref: Any = None
    refunded: bool = False


@dataclass
class Refund:
    refund_id: str
    capture: Capture
    amount_usd: float
    ref: Any = None


@runtime_checkable
class SettlementBackend(Protocol):
    def authorize(self, task_id: str, payee: str, amount_usd: float, idem_key: str) -> Authorization: ...
    def capture(self, auth: Authorization, amount_usd: float) -> Capture: ...
    def void(self, auth: Authorization) -> Authorization: ...
    def refund(self, capture: Capture) -> Refund: ...


# =============================================================== ledger-backed
class LedgerSettlement:
    """Escrow semantics on the simulated Ledger. One capture per authorization: the
    uncaptured remainder is released at capture time. `receipt_costs` records every
    capture (execution id = auth idem_key) for `Ledger.reconcile`."""

    def __init__(self, ledger: Ledger, principal: str, policy_ref: str = "settlement"):
        self.ledger, self.principal, self.policy_ref = ledger, principal, policy_ref
        self._auths: dict[str, Authorization] = {}
        self._captures: dict[str, Capture] = {}
        self._refunds: dict[str, Refund] = {}
        self.receipt_costs: dict[str, float] = {}
        self.stats = {"authorized": 0, "captured": 0, "voided": 0, "refunded": 0}

    def authorize(self, task_id: str, payee: str, amount_usd: float, idem_key: str) -> Authorization:
        if idem_key in self._auths:
            return self._auths[idem_key]
        r = self.ledger.reserve(self.principal, task_id, amount_usd, key=f"{idem_key}:authorize",
                                auth=self.policy_ref)
        a = Authorization(r.reservation_id, task_id, payee, amount_usd, idem_key, ref=r)
        self._auths[idem_key] = a
        self.stats["authorized"] += 1
        return a

    def capture(self, auth: Authorization, amount_usd: float) -> Capture:
        if auth.idem_key in self._captures:
            return self._captures[auth.idem_key]
        if auth.status == "voided":
            raise SettlementError(f"cannot capture voided authorization {auth.auth_id}")
        if to_micros(amount_usd) > to_micros(auth.amount_usd):
            raise SettlementError("capture exceeds authorized amount")
        entry = None
        if to_micros(amount_usd) > 0:
            entry = self.ledger.settle(auth.auth_id, auth.payee, amount_usd, key=f"{auth.idem_key}:capture",
                                       auth=self.policy_ref, execution_id=auth.idem_key)
            self.receipt_costs[auth.idem_key] = amount_usd
        self.ledger.release(auth.auth_id, key=f"{auth.idem_key}:capture-release")
        auth.status = "captured"
        c = Capture(f"cap-{auth.auth_id}", auth, amount_usd, ref=entry)
        self._captures[auth.idem_key] = c
        self.stats["captured"] += 1
        return c

    def void(self, auth: Authorization) -> Authorization:
        if auth.status == "voided":
            return auth
        if auth.status == "captured":
            raise SettlementError("cannot void a captured authorization; refund it instead")
        self.ledger.release(auth.auth_id, key=f"{auth.idem_key}:void")
        auth.status = "voided"
        self.stats["voided"] += 1
        return auth

    def refund(self, capture: Capture) -> Refund:
        key = capture.auth.idem_key
        if key in self._refunds:
            return self._refunds[key]
        entry: Optional[LedgerEntry] = capture.ref
        ref = self.ledger.refund(entry, key=f"{key}:refund", principal=self.principal) if entry else None
        capture.refunded = True
        r = Refund(f"ref-{capture.capture_id}", capture, capture.amount_usd, ref=ref)
        self._refunds[key] = r
        self.stats["refunded"] += 1
        return r


# =============================================================== x402 (testnet skeleton)
# Only networks the fork itself labels as testnets (spec v2 sec. 11.1; evm v1 constants).
X402_TESTNETS: dict[str, str] = {
    "base-sepolia": "eip155:84532", "eip155:84532": "eip155:84532",
    "avalanche-fuji": "eip155:43113", "eip155:43113": "eip155:43113",
}
# Default asset only where the fork pins one for a testnet (python/x402/mechanisms/evm/constants.py).
X402_TESTNET_USDC = {"eip155:84532": {"address": "0x036CbD53842c5426634e7929541eC2318f3dCF7e",
                                      "name": "USDC", "version": "2", "decimals": 6}}


class X402Transport(Protocol):
    """Injected I/O. verify/settle mirror facilitator POST /verify and /settle (request body
    {x402Version, paymentPayload, paymentRequirements}). capture/void/refund are the
    authCapture captureAuthorizer's escrow calls; x402 does not standardise them as
    facilitator endpoints, so a real transport must implement them as the authorizer."""

    def verify(self, body: dict) -> dict: ...
    def settle(self, body: dict) -> dict: ...
    def capture(self, payment: dict, amount: str) -> dict: ...
    def void(self, payment: dict) -> dict: ...
    def refund(self, payment: dict, amount: str) -> dict: ...


Signer = Callable[[str, dict], dict]   # (scheme, fields to sign) -> {"signature": ..., optional "nonce"}


class X402Settlement:
    """x402-shaped settlement against an injected transport. Testnet only, spend-capped.

    scheme="exact":       authorize builds requirements + signed payload and holds the amount
                          against the spend cap locally (nothing sent). capture sends it to
                          /verify then /settle (the transfer). void discards it. refund is
                          impossible: exact has no mechanism for returning funds.
    scheme="authCapture": authorize sends the payload to /verify and /settle, which for
                          autoCapture=false locks funds in escrow; capture/void/refund call the
                          captureAuthorizer operations through the transport. This is the
                          mapping for Pricing.terms == "escrow_on_verification".
    Amounts: 1 SIM-USD is mapped to 1 testnet USDC (6 decimals = ledger micro-units). Testnet
    tokens have no value; never point this at a mainnet."""

    def __init__(self, *, network: str, spend_cap_usd: Optional[float], transport: X402Transport,
                 pay_to: str, payer: str, signer: Signer, scheme: str = "exact",
                 asset: Optional[dict] = None, max_timeout_seconds: int = 60,
                 capture_authorizer: Optional[str] = None, token_collector: Optional[str] = None,
                 capture_window_s: int = 3600, refund_window_s: int = 86400,
                 resource_url: str = "urn:economic-intelligence:task",
                 clock: Callable[[], float] = time.time):
        if network not in X402_TESTNETS:
            raise SettlementError(f"refusing network {network!r}: X402Settlement is testnet-only "
                                  f"({sorted(X402_TESTNETS)})")
        if spend_cap_usd is None or not math.isfinite(spend_cap_usd) or spend_cap_usd <= 0:
            raise SettlementError("an explicit, positive, finite per-run spend cap is required")
        if scheme not in ("exact", "authCapture"):
            raise SettlementError(f"unsupported scheme {scheme!r}")
        self.network = X402_TESTNETS[network]
        self.asset = asset or X402_TESTNET_USDC.get(self.network)
        if not self.asset:
            raise SettlementError(f"no default testnet asset for {self.network}; pass asset=")
        if scheme == "authCapture" and not (capture_authorizer and token_collector):
            raise SettlementError("authCapture needs capture_authorizer and token_collector addresses")
        self.scheme, self.spend_cap_usd, self.transport = scheme, float(spend_cap_usd), transport
        self.pay_to, self.payer, self.signer = pay_to, payer, signer
        self.max_timeout_seconds, self.capture_authorizer = max_timeout_seconds, capture_authorizer
        self.token_collector, self.resource_url, self.clock = token_collector, resource_url, clock
        self.capture_window_s, self.refund_window_s = capture_window_s, refund_window_s
        self.committed_micros = 0
        self._auths: dict[str, Authorization] = {}
        self._captures: dict[str, Capture] = {}
        self._refunds: dict[str, Refund] = {}
        self.log: list[tuple[str, dict]] = []

    # ------------------------------------------------------------- message builders
    def build_requirements(self, amount_usd: float, pay_to: Optional[str] = None) -> dict:
        now = int(self.clock())
        extra: dict[str, Any] = {"name": self.asset["name"], "version": self.asset["version"]}
        if self.scheme == "authCapture":
            extra.update({"captureAuthorizer": self.capture_authorizer,
                          "captureDeadline": now + self.capture_window_s,
                          "refundDeadline": now + self.capture_window_s + self.refund_window_s,
                          "feeRecipient": "0x0000000000000000000000000000000000000000",
                          "minFeeBps": 0, "maxFeeBps": 0, "autoCapture": False,
                          "assetTransferMethod": "eip3009"})
        return {"scheme": self.scheme, "network": self.network, "amount": str(to_micros(amount_usd)),
                "asset": self.asset["address"], "payTo": pay_to or self.pay_to,
                "maxTimeoutSeconds": self.max_timeout_seconds, "extra": extra}

    def build_payment_required(self, requirements: dict, description: str = "") -> dict:
        return {"x402Version": 2, "resource": {"url": self.resource_url, "description": description[:240]},
                "accepts": [requirements]}

    def build_payload(self, requirements: dict, idem_key: str) -> dict:
        now = int(self.clock())
        seed = hashlib.sha256(f"{idem_key}|{requirements['amount']}|{requirements['payTo']}".encode()).hexdigest()
        authz = {"from": self.payer,
                 "to": requirements["payTo"] if self.scheme == "exact" else self.token_collector,
                 "value": requirements["amount"], "validAfter": "0",
                 "validBefore": str(now + self.max_timeout_seconds), "nonce": "0x" + seed}
        body: dict[str, Any] = {"authorization": authz}
        if self.scheme == "authCapture":
            body["salt"] = "0x" + hashlib.sha256(f"salt|{seed}".encode()).hexdigest()
        signed = self.signer(self.scheme, {"requirements": requirements, **body})
        if "nonce" in signed:          # authCapture: nonce is the payer-agnostic PaymentInfo hash
            authz["nonce"] = signed["nonce"]
        body["signature"] = signed["signature"]
        return {"x402Version": 2, "resource": {"url": self.resource_url}, "accepted": requirements,
                "payload": body, "extensions": {}}

    def _send(self, op: str, *args) -> dict:
        resp = getattr(self.transport, op)(*args)
        self.log.append((op, resp))
        return resp

    def _verify_and_settle(self, payload: dict, requirements: dict) -> dict:
        body = {"x402Version": 2, "paymentPayload": payload, "paymentRequirements": requirements}
        v = self._send("verify", body)
        if not v.get("isValid"):
            raise SettlementError(f"x402 verify failed: {v.get('invalidReason')}")
        s = self._send("settle", body)
        if not s.get("success"):
            raise SettlementError(f"x402 settle failed: {s.get('errorReason')}")
        if s.get("network") not in (None, self.network):
            raise SettlementError("facilitator settled on an unexpected network")
        return s

    # ------------------------------------------------------------- backend protocol
    def authorize(self, task_id: str, payee: str, amount_usd: float, idem_key: str) -> Authorization:
        if idem_key in self._auths:
            return self._auths[idem_key]
        amt = to_micros(amount_usd)
        if amt <= 0:
            raise SettlementError("amount must be positive")
        if self.committed_micros + amt > to_micros(self.spend_cap_usd):
            raise SettlementError("per-run spend cap exceeded")
        req = self.build_requirements(amount_usd, payee)
        payload = self.build_payload(req, idem_key)
        ref: dict[str, Any] = {"requirements": req, "payload": payload, "settle": None}
        if self.scheme == "authCapture":
            ref["settle"] = self._verify_and_settle(payload, req)   # funds locked in escrow
        self.committed_micros += amt
        a = Authorization(f"x402-{payload['payload']['authorization']['nonce'][:18]}", task_id, payee,
                          amount_usd, idem_key, ref=ref)
        self._auths[idem_key] = a
        return a

    def capture(self, auth: Authorization, amount_usd: float) -> Capture:
        if auth.idem_key in self._captures:
            return self._captures[auth.idem_key]
        if auth.status == "voided":
            raise SettlementError("cannot capture a voided authorization")
        if to_micros(amount_usd) > to_micros(auth.amount_usd):
            raise SettlementError("capture exceeds authorized amount")
        if self.scheme == "exact":
            if to_micros(amount_usd) != to_micros(auth.amount_usd):
                raise SettlementError("exact scheme cannot capture a partial amount")
            resp = self._verify_and_settle(auth.ref["payload"], auth.ref["requirements"])
        else:
            resp = self._send("capture", auth.ref["settle"], str(to_micros(amount_usd)))
            if not resp.get("success"):
                raise SettlementError(f"capture failed: {resp.get('errorReason')}")
        self.committed_micros -= to_micros(auth.amount_usd) - to_micros(amount_usd)
        auth.status = "captured"
        c = Capture(f"cap-{auth.auth_id}", auth, amount_usd, ref=resp)
        self._captures[auth.idem_key] = c
        return c

    def void(self, auth: Authorization) -> Authorization:
        if auth.status == "voided":
            return auth
        if auth.status == "captured":
            raise SettlementError("cannot void a captured authorization; refund it instead")
        if self.scheme == "authCapture":
            resp = self._send("void", auth.ref["settle"])
            if not resp.get("success"):
                raise SettlementError(f"void failed: {resp.get('errorReason')}")
        self.committed_micros -= to_micros(auth.amount_usd)
        auth.status = "voided"
        return auth

    def refund(self, capture: Capture) -> Refund:
        key = capture.auth.idem_key
        if key in self._refunds:
            return self._refunds[key]
        if self.scheme == "exact":
            raise SettlementError("x402 exact has no mechanism for returning funds; use authCapture")
        resp = self._send("refund", capture.auth.ref["settle"], str(to_micros(capture.amount_usd)))
        if not resp.get("success"):
            raise SettlementError(f"refund failed: {resp.get('errorReason')}")
        capture.refunded = True
        r = Refund(f"ref-{capture.capture_id}", capture, capture.amount_usd, ref=resp)
        self._refunds[key] = r
        return r
