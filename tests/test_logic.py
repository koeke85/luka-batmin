import pytest
from main import Member, Activity, Setting, OpFund, Base, engine

def setup_module():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

def test_fee_calculation_rules(client, db_session):
    # 1. 設定參數
    client.post("/update_system_settings", data={
        "system_name": "測試系統",
        "default_court_fee": 200,
        "ball_price_per_tube": 600,
        "balls_per_tube": 12,
        "maintenance_fee": 10,
        "max_fee_cap": 100,
        "temp_member_fee": 100,
        "low_balance_threshold": 200
    })
    
    # 2. 建立會員
    client.post("/add_member", data={"name": "常規會員", "member_type": "regular", "household": "A"})
    client.post("/add_member", data={"name": "臨時會員", "member_type": "temporary", "household": "B"})
    
    # 3. 發起活動 (場地200, 球錢100) -> 總 300
    client.post("/launch_activity", data={"activity_date": "2025-01-01", "court_fee": 200, "ball_fee": 100})
    
    # 4. 加入參與者
    # 2人參加 -> (300/2) + 10 = 160. 超過 100 cap，常規應扣 100，臨時應扣 100
    client.post("/add_participant", data={"activity_id": 1, "member_id": 1}) # 常規
    client.post("/add_participant", data={"activity_id": 1, "member_id": 2}) # 臨時
    
    # 5. 驗證結果
    m1 = db_session.query(Member).filter(Member.name=="常規會員").first()
    m2 = db_session.query(Member).filter(Member.name=="臨時會員").first()
    
    assert m1.balance == -100
    assert m2.balance == -100
    
    # 驗證維運金
    fund = db_session.query(OpFund).first()
    # 常規: (300/2)+10=160, cap=100. 160>100, 基金補助 60。
    # 規則：基金餘額 += maintenance_fee(10) - 補助(60) = -50
    # 臨時：差額(100-100)=0 進入基金。
    # 總基金應為 -50
    assert fund.balance == -50
