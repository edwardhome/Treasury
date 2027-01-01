from .base import Bank
class CTBC(Bank):
    key="ctbc";label="中信銀行";aliases=("中國信託","中信銀行");domains=("ctbcbank.com",)
class Post(Bank):
    key="post";label="中華郵政";aliases=("中華郵政",);domains=("post.gov.tw",)
class Rakuten(Bank):
    key="rakuten";label="樂天銀行";aliases=("樂天銀行",);domains=("rakuten-bank.com.tw",)
