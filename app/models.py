from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

class Campaign(Strict):
    name: str = Field(min_length=1,max_length=160)
    portal_title: str = Field(default='',max_length=160)
    brief: str = Field(default='',max_length=12000)
    url: str = Field(default='',max_length=2000)
    rights_evidence: str = Field(default='',max_length=5000)
    accepted: bool = False
    deadline: float | None = Field(default=None,gt=0)
    terms_checked: float | None = Field(default=None,gt=0)
    payout: str = Field(default='',max_length=2000)
    remaining_budget: str = Field(default='',max_length=300)
    eligibility: str = Field(default='',max_length=2000)
    account_ids: list[str] = Field(default_factory=list,max_length=10)
    allowed_hosts: list[str] = Field(default_factory=list,max_length=20)
    platforms: list[Literal['youtube','instagram']] = Field(default_factory=lambda:['youtube','instagram'],min_length=1,max_length=2)
    min_duration: int = Field(default=20,ge=10,le=60)
    max_duration: int = Field(default=60,ge=10,le=60)
    clips_per_source: int = Field(default=3,ge=1,le=10)
    daily_limit: int = Field(default=2,ge=1,le=2)
    language: str = Field(default='en',pattern=r'^[a-z]{2,3}$')
    layout: Literal['blur','crop','split'] = 'blur'
    facecam: tuple[float,float,float,float] | None = None
    attribution: str = Field(default='',max_length=300)
    disclosure: str = Field(default='',max_length=300)
    hashtags: str = Field(default='',max_length=300)
    posting_hours: list[int] = Field(default_factory=lambda:[18,20],min_length=1,max_length=2)
    submission_window_minutes: int = Field(default=30,ge=5,le=1440)
    made_for_kids: bool = False
    paid_promotion: bool = False
    altered_media: bool = False
    @model_validator(mode='after')
    def valid(self):
        if self.max_duration < self.min_duration:
            raise ValueError('Maximum duration must exceed minimum')
        if any(h < 0 or h > 23 for h in self.posting_hours) or len(set(self.posting_hours)) != len(self.posting_hours):
            raise ValueError('Choose distinct posting hours between 0 and 23')
        if self.layout == 'split' and not self.facecam:
            raise ValueError('Split layout needs a facecam rectangle')
        if self.facecam:
            x,y,w,h = self.facecam
            if not (0 <= x < 1 and 0 <= y < 1 and w > 0 and h > 0 and x+w <= 1 and y+h <= 1):
                raise ValueError('Facecam must fit inside the frame')
        return self

class SourceImport(Strict):
    campaign_id: str
    path: str = Field(default='',max_length=2000)
    url: str = Field(default='',max_length=2000)
    evidence: str = Field(min_length=10,max_length=5000)
    @model_validator(mode='after')
    def one_source(self):
        if bool(self.path) == bool(self.url):
            raise ValueError('Choose one local path or source URL')
        return self

class ClipEdit(Strict):
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    title: str = Field(min_length=1,max_length=100)
    caption_text: str | None = Field(default=None,max_length=12000)
    layout: Literal['blur','crop','split'] = 'blur'
    facecam: tuple[float,float,float,float] | None = None
    @model_validator(mode='after')
    def valid(self):
        if self.end <= self.start:
            raise ValueError('End must follow start')
        Campaign(name='validation',layout=self.layout,facecam=self.facecam)
        return self

class Ledger(Strict):
    campaign_id: str
    kind: Literal['estimate','approved','received','fee']
    currency: str = Field(default='INR',pattern=r'^[A-Z]{3}$')
    amount: Decimal = Field(gt=0,max_digits=12,decimal_places=2)
    evidence: str = Field(min_length=10,max_length=2000)
