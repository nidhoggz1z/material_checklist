"""CP input DTO extended from the compatible flat contract."""
from dataclasses import dataclass, field

from task_models import Amount, BusinessObject, Collateral, CreateTaskRequest, Identifier, JointGuarantor, Subcontract


class ReplyInfo(BusinessObject):
    grtstlLrgclssRcmbCd: str | None = None
    grtstlLrgclssRcmbCdNm: str | None = None
    primGrtstlLrgclssRcmbCd: str | None = None
    primGrtstlLrgclssRcmbCdNm: str | None = None
    subcontractCollateralRelInfoList: list[Collateral] | None = None


class PayoutPreAcceptInfo(BusinessObject):
    cstId: str | None = None
    cstNm: str | None = None
    ccy: str | None = None
    dsbrAmt: Amount | None = None


class ContractInfo(BusinessObject):
    contractNum: str | None = None
    cstId: str | None = None
    cstNm: str | None = None
    ctrCharClcd: str | None = None
    ctrCharClNm: str | None = None
    contractNatureCode: str | None = None
    contractNatureNm: str | None = None
    ctrAspdId: str | None = None
    ctrAspdNm: str | None = None
    grtstlRcmbCd: str | None = None
    grtstlRcmbNm: str | None = None
    primGrtstl: str | None = None
    primGrtstlNm: str | None = None
    ccy: str | None = None
    ctrTamt: Amount | None = None


class SubcontractInfo(Subcontract):
    jntGnrInfInfoList: list[JointGuarantor] | None = None
    subcontractCollateralRelInfoList: list[Collateral] | None = None


class PayoutInfo(BusinessObject):
    expdtrHpnChar: str | None = None
    expdtrHpnCharNm: str | None = None
    expdtrCharCd: str | None = None
    expdtrCharNm: str | None = None
    fndsPymd: str | None = None
    fndsPymdNm: str | None = None
    ccy: str | None = None
    expdtrTamt: Amount | None = None


class CPRequest(CreateTaskRequest):
    aspdNm: Identifier
    replyCstId: str | None = None
    replyCstNm: str | None = None
    replyInfo: ReplyInfo | None = None
    payoutPreAcceptInfo: PayoutPreAcceptInfo | None = None
    contractInfo: ContractInfo | None = None
    subcontractInfoList: list[SubcontractInfo] | None = None
    subcontracts: list[SubcontractInfo] | None = None
    payoutInfoList: list[PayoutInfo] | None = None
    payoutList: list[PayoutInfo] | None = None
    subcontractList: list[SubcontractInfo] | None = None


@dataclass(frozen=True, slots=True)
class AcceptedInput:
    original: dict
    normalized: dict
    raw_body: bytes | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class RejectedInput:
    identity: dict[str, str | None]
    missing: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SyncError:
    status: int
    reply: str
