from fastapi import FastAPI, Request, Form, Depends, HTTPException, status
from fastapi.templating import Jinja2Templates
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import create_engine, Column, Integer, String, Float, ForeignKey, Date
from sqlalchemy.orm import declarative_base, sessionmaker, relationship, Session
from datetime import date, timedelta, datetime
import os
import io
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
import bcrypt
from jose import jwt, JWTError

SECRET_KEY = "super-secret-key-change-this" # 在生產環境務必使用強密碼
ALGORITHM = "HS256"

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()

def verify_password(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode(), hashed.encode())

# --- 資料庫設定 (SQLite) ---
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./badminton.db")
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

# --- 資料庫模型 ---
print(f"DEBUG main: id(Base)={id(Base)}")
class Member(Base):
    __tablename__ = "members"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)
    household = Column(String, default="") # 新增戶別欄位
    member_type = Column(String) # 'regular' (常規) 或 'temporary' (臨時)
    balance = Column(Integer, default=0) # 儲值金
    records = relationship("ActivityRecord", back_populates="member")

class Activity(Base):
    __tablename__ = "activities"
    id = Column(Integer, primary_key=True, index=True)
    activity_date = Column(Date, default=date.today)
    court_fee = Column(Integer, default=0)
    ball_fee = Column(Integer, default=0)
    total_people = Column(Integer, default=0)
    is_finalized = Column(Integer, default=0) # 0: 報名中, 1: 已結算
    records = relationship("ActivityRecord", back_populates="activity")

class ActivityRecord(Base):
    __tablename__ = "activity_records"
    id = Column(Integer, primary_key=True, index=True)
    activity_id = Column(Integer, ForeignKey("activities.id"))
    member_id = Column(Integer, ForeignKey("members.id"))
    deducted_amount = Column(Integer, default=0)
    
    activity = relationship("Activity", back_populates="records")
    member = relationship("Member", back_populates="records")

class OpFund(Base):
    __tablename__ = "op_fund"
    id = Column(Integer, primary_key=True, index=True)
    balance = Column(Integer, default=0)

class BalanceHistory(Base):
    __tablename__ = "balance_history"
    id = Column(Integer, primary_key=True, index=True)
    member_id = Column(Integer, ForeignKey("members.id"))
    amount_changed = Column(Integer)
    description = Column(String)
    timestamp = Column(Date, default=date.today)

class Setting(Base):
    __tablename__ = "settings"
    key = Column(String, primary_key=True, index=True)
    value = Column(String)

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, unique=True, index=True)
    hashed_password = Column(String)

Base.metadata.create_all(bind=engine)

# --- FastAPI 應用程式 ---
app = FastAPI()
templates = Jinja2Templates(directory="templates")

# 取得資料庫連線的依賴函式
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def get_setting(db: Session, key: str, default: str) -> str:
    setting = db.query(Setting).filter(Setting.key == key).first()
    if not setting:
        setting = Setting(key=key, value=default)
        db.add(setting)
        db.commit()
    return setting.value

def get_op_fund(db: Session) -> OpFund:
    fund = db.query(OpFund).first()
    if not fund:
        fund = OpFund(balance=0)
        db.add(fund)
        db.commit()
    return fund

def calculate_activity_fees(db: Session, activity: Activity):
    maintenance_fee = int(get_setting(db, "maintenance_fee", "10"))
    max_fee_cap = int(get_setting(db, "max_fee_cap", "100"))
    ball_price_per_tube = int(get_setting(db, "ball_price_per_tube", "600"))
    balls_per_tube = int(get_setting(db, "balls_per_tube", "12"))
    ball_unit_price = int(ball_price_per_tube / balls_per_tube)

    total_people = len(activity.records)
    if total_people == 0:
        return 0, 0, 0, 0

    new_balls = total_people // 2
    ball_fee = new_balls * ball_unit_price

    calculated_reg_fee = int((activity.court_fee + ball_fee) / total_people) + maintenance_fee
    reg_fee = min(calculated_reg_fee, max_fee_cap)

    return ball_fee, calculated_reg_fee, reg_fee, total_people

class NotAuthenticatedException(Exception):
    pass

@app.exception_handler(NotAuthenticatedException)
async def auth_exception_handler(request: Request, exc: NotAuthenticatedException):
    return RedirectResponse(url="/login")

def get_current_user(request: Request) -> str | None:
    token = request.cookies.get("access_token")
    if not token:
        return None
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return payload.get("sub")
    except JWTError:
        return None

def require_auth(request: Request):
    user = get_current_user(request)
    if not user:
        raise NotAuthenticatedException()
    return user


@app.get("/login")
def login_page(request: Request):
    return templates.TemplateResponse(request=request, name="login.html", context={"request": request})

@app.post("/login")
def login(username: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    # 簡易認證：第一次建立管理員
    user = db.query(User).filter(User.username == username).first()
    if not user:
        if username == "admin" and password == "admin": # 預設密碼
            user = User(username=username, hashed_password=hash_password(password))
            db.add(user)
            db.commit()
        else:
            return RedirectResponse("/login?error=1", status_code=303)
    elif not verify_password(password, user.hashed_password):
        return RedirectResponse("/login?error=1", status_code=303)
        
    access_token = jwt.encode({"sub": username}, SECRET_KEY, algorithm=ALGORITHM)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(key="access_token", value=access_token, httponly=True)
    return response

@app.post("/logout")
def logout():
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie("access_token")
    return response


@app.get("/")
def read_root(request: Request, db: Session = Depends(get_db), user: str = Depends(require_auth)):
    current_activity = db.query(Activity).filter(Activity.is_finalized == 0).first()
    members = db.query(Member).all()
    active_participant_ids = []
    if current_activity:
        active_participant_ids = [r.member_id for r in current_activity.records]
    
    settings = {
        "system_name": get_setting(db, "system_name", "羽球管理系統"),
        "default_court_fee": int(get_setting(db, "default_court_fee", "270")),
        "ball_price_per_tube": int(get_setting(db, "ball_price_per_tube", "600")),
        "balls_per_tube": int(get_setting(db, "balls_per_tube", "12")),
        "maintenance_fee": int(get_setting(db, "maintenance_fee", "10")),
        "max_fee_cap": int(get_setting(db, "max_fee_cap", "100")),
        "temp_member_fee": int(get_setting(db, "temp_member_fee", "100")),
        "low_balance_threshold": int(get_setting(db, "low_balance_threshold", "200")),
    }
    
    return templates.TemplateResponse(
        request=request,
        name="home.html", 
        context={
            "current_activity": current_activity, 
            "members": members,
            "active_participant_ids": active_participant_ids,
            "settings": settings,
            "user": user
        }
    )


@app.get("/analysis")
def read_analysis(request: Request, user: str = Depends(require_auth), db: Session = Depends(get_db)):
    activities_objs = db.query(Activity).all()
    # 將 SQLAlchemy 物件轉換為簡單的字典清單，以便 JSON 序列化
    activities_data = [
        {
            "activity_date": act.activity_date.strftime("%Y-%m-%d") if act.activity_date else "",
            "total_people": act.total_people,
            "court_fee": act.court_fee,
            "ball_fee": act.ball_fee
        }
        for act in activities_objs
    ]
    return templates.TemplateResponse(
        request=request,
        name="analysis.html",
        context={"activities": activities_data}
    )

@app.get("/summary")
def read_summary(request: Request, user: str = Depends(require_auth), db: Session = Depends(get_db)):
    members = db.query(Member).all()
    fund = get_op_fund(db)
    total_balance = sum(m.balance for m in members)
    
    # 計算總球費 (歷史所有活動的 ball_fee 之和)
    activities = db.query(Activity).all()
    total_ball_exp = sum(a.ball_fee for a in activities)
    total_court_exp = sum(a.court_fee for a in activities)
    
    return templates.TemplateResponse(
        request=request,
        name="summary.html",
        context={
            "op_fund_balance": fund.balance,
            "total_court_exp": total_court_exp,
            "total_fee_income": fund.balance + total_court_exp
        }
    )

@app.get("/history")
def read_history(request: Request, user: str = Depends(require_auth), db: Session = Depends(get_db)):
    # 獲取已結算活動 (由舊到新，為了計算累計)
    activities = db.query(Activity).filter(Activity.is_finalized == 1).order_by(Activity.activity_date.asc()).all()
    
    history_data = []
    cumulative_surplus = 0
    maintenance_fee = int(get_setting(db, "maintenance_fee", "10"))
    max_fee_cap = int(get_setting(db, "max_fee_cap", "100"))
    
    for act in activities:
        total_expense = act.court_fee + act.ball_fee
        total_revenue = sum(r.deducted_amount for r in act.records)
        net_surplus = total_revenue - total_expense
        cumulative_surplus += net_surplus
        
        divisor = act.total_people if act.total_people else 1
        calculated_reg_fee = int((act.court_fee + act.ball_fee) / divisor) + maintenance_fee
        reg_fee = min(calculated_reg_fee, max_fee_cap)
        
        history_data.append({
            "act": act,
            "total_expense": total_expense,
            "total_revenue": total_revenue,
            "net_surplus": net_surplus,
            "cumulative_surplus": cumulative_surplus,
            "formula": f"((場{act.court_fee}+球{act.ball_fee})/{act.total_people or 1})+{maintenance_fee}={calculated_reg_fee}, 取 min={reg_fee}",
            "is_capped": calculated_reg_fee > max_fee_cap
        })
        
    # group by year-month (newest first)
    from collections import OrderedDict
    grouped = OrderedDict()
    for item in reversed(history_data):
        ym = item["act"].activity_date.strftime("%Y-%m")
        if ym not in grouped:
            grouped[ym] = {"list": [], "total_net": 0, "count": 0}
        grouped[ym]["list"].append(item)
        grouped[ym]["total_net"] += item["net_surplus"]
        grouped[ym]["count"] += 1

    return templates.TemplateResponse(
        request=request,
        name="history.html",
        context={"history_data": reversed(history_data), "grouped": grouped}
    )

@app.get("/settings")
def read_settings(request: Request, user: str = Depends(require_auth), db: Session = Depends(get_db)):
    settings = {
        "system_name": get_setting(db, "system_name", "羽球管理系統"),
        "default_court_fee": get_setting(db, "default_court_fee", "270"),
        "ball_price_per_tube": get_setting(db, "ball_price_per_tube", "600"),
        "balls_per_tube": get_setting(db, "balls_per_tube", "12"),
        "maintenance_fee": get_setting(db, "maintenance_fee", "10"),
        "max_fee_cap": get_setting(db, "max_fee_cap", "100"),
        "temp_member_fee": get_setting(db, "temp_member_fee", "100"),
        "low_balance_threshold": get_setting(db, "low_balance_threshold", "200"),
    }
    members = db.query(Member).all()
    fund = get_op_fund(db)
    users = db.query(User).all()
    is_super = (user == "admin")
    return templates.TemplateResponse(
        request=request,
        name="settings.html",
        context={"settings": settings, "members": members, "op_fund_balance": fund.balance, "users": users, "is_super": is_super}
    )


@app.post("/settings/change_password")
def change_password(
    current_password: str = Form(...),
    new_password: str = Form(...),
    user: str = Depends(require_auth),
    db: Session = Depends(get_db)
):
    db_user = db.query(User).filter(User.username == user).first()
    if db_user and verify_password(current_password, db_user.hashed_password):
        db_user.hashed_password = hash_password(new_password)
        db.commit()
    return RedirectResponse(url="/settings", status_code=303)


@app.post("/settings/add_admin")
def add_admin(
    new_username: str = Form(...),
    new_password: str = Form(...),
    user: str = Depends(require_auth),
    db: Session = Depends(get_db)
):
    if user != "admin":
        return RedirectResponse(url="/settings", status_code=303)
    existing = db.query(User).filter(User.username == new_username).first()
    if not existing:
        db.add(User(username=new_username, hashed_password=hash_password(new_password)))
        db.commit()
    return RedirectResponse(url="/settings", status_code=303)


@app.post("/settings/edit_admin")
def edit_admin(
    edit_username: str = Form(...),
    edit_password: str = Form(...),
    user: str = Depends(require_auth),
    db: Session = Depends(get_db)
):
    if user != "admin" and user != edit_username:
        return RedirectResponse(url="/settings", status_code=303)
    db_user = db.query(User).filter(User.username == edit_username).first()
    if db_user:
        db_user.hashed_password = hash_password(edit_password)
        db.commit()
    return RedirectResponse(url="/settings", status_code=303)


@app.post("/settings/delete_admin")
def delete_admin(
    delete_username: str = Form(...),
    user: str = Depends(require_auth),
    db: Session = Depends(get_db)
):
    if user != "admin" or user == delete_username:
        return RedirectResponse(url="/settings", status_code=303)
    db.query(User).filter(User.username == delete_username).delete()
    db.commit()
    return RedirectResponse(url="/settings", status_code=303)


@app.post("/admin/reset")
def admin_reset(
    admin_user: str = Form(...),
    admin_pass: str = Form(...),
    db: Session = Depends(get_db)
):
    db_user = db.query(User).filter(User.username == admin_user).first()
    if not db_user or not verify_password(admin_pass, db_user.hashed_password):
        raise HTTPException(status_code=403, detail="Invalid admin credentials")
    db.query(ActivityRecord).delete()
    db.query(Activity).delete()
    db.query(BalanceHistory).delete()
    db.query(Member).delete()
    db.query(OpFund).delete()
    db.query(Setting).delete()
    db.query(User).delete()
    db.commit()
    db.add(User(username="admin", hashed_password=hash_password("admin")))
    db.add(OpFund(balance=0))
    db.commit()
    return RedirectResponse(url="/login", status_code=303)


@app.post("/reset_activity/{activity_id}")
def reset_activity(activity_id: int, user: str = Depends(require_auth), db: Session = Depends(get_db)):
    # 刪除報名中的活動，並清空相關的 ActivityRecord
    activity = db.query(Activity).filter(Activity.id == activity_id, Activity.is_finalized == 0).first()
    if activity:
        db.query(ActivityRecord).filter(ActivityRecord.activity_id == activity_id).delete()
        db.delete(activity)
        db.commit()
    return RedirectResponse(url="/", status_code=303)

@app.post("/launch_activity")
def launch_activity(
    activity_date: date = Form(...),
    court_fee: int = Form(...),
    ball_fee: int = Form(...),
    user: str = Depends(require_auth), db: Session = Depends(get_db)
):
    new_activity = Activity(
        activity_date=activity_date,
        court_fee=court_fee,
        ball_fee=ball_fee,
        total_people=0,
        is_finalized=0
    )
    db.add(new_activity)
    db.commit()
    return RedirectResponse(url="/", status_code=303)

@app.post("/add_member")
def add_member(
    name: str = Form(...), 
    member_type: str = Form(...), 
    household: str = Form(""),
    user: str = Depends(require_auth), db: Session = Depends(get_db)
):
    new_member = Member(name=name, member_type=member_type, household=household, balance=0)
    db.add(new_member)
    db.commit()
    return RedirectResponse(url="/", status_code=303)

@app.post("/add_participant")
def add_participant(
    activity_id: int = Form(...),
    member_id: int = Form(...),
    user: str = Depends(require_auth), db: Session = Depends(get_db)
):
    activity = db.query(Activity).filter(Activity.id == activity_id).first()
    member = db.query(Member).filter(Member.id == member_id).first()
    
    if not activity or not member:
        return {"error": "活動或會員不存在"}
        
    # 檢查是否已在名單中
    exists = db.query(ActivityRecord).filter(
        ActivityRecord.activity_id == activity_id,
        ActivityRecord.member_id == member_id
    ).first()
    if exists:
        return RedirectResponse(url="/", status_code=303)
        
    # 如果活動已經結算 (is_finalized == 1)，則是最後追加，這時需要個別計算並立即扣除！
    if activity.is_finalized == 1:
        maintenance_fee = int(get_setting(db, "maintenance_fee", "10"))
        max_fee_cap = int(get_setting(db, "max_fee_cap", "100"))
        temp_member_fee = int(get_setting(db, "temp_member_fee", "100"))
        
        # 計算追加後的費用
        new_total_people = activity.total_people + 1
        new_balls = new_total_people // 2
        ball_price_per_tube = int(get_setting(db, "ball_price_per_tube", "600"))
        balls_per_tube = int(get_setting(db, "balls_per_tube", "12"))
        ball_unit_price = int(ball_price_per_tube / balls_per_tube)
        new_ball_fee = new_balls * ball_unit_price
        
        calculated_reg_fee = int((activity.court_fee + new_ball_fee) / new_total_people) + maintenance_fee
        reg_fee = min(calculated_reg_fee, max_fee_cap)
        
        fee = temp_member_fee if member.member_type == 'temporary' else reg_fee
        
        member.balance -= fee
        record = ActivityRecord(activity_id=activity.id, member_id=member.id, deducted_amount=fee)
        activity.total_people = new_total_people
        activity.ball_fee = new_ball_fee
        
        # 維運金跟著變動
        fund = get_op_fund(db)
        if member.member_type == 'temporary':
            fund.balance += (temp_member_fee - reg_fee)
        else:
            if calculated_reg_fee > max_fee_cap:
                fund.balance -= (calculated_reg_fee - max_fee_cap)
            fund.balance += maintenance_fee
            
        db.add(record)
        db.add(BalanceHistory(
            member_id=member.id,
            amount_changed=-fee,
            description=f"活動追加扣款 - {activity.activity_date}"
        ))
    else:
        # 未結算的活動：只加入關聯不扣款
        record = ActivityRecord(activity_id=activity.id, member_id=member.id, deducted_amount=0)
        activity.total_people += 1
        db.add(record)
        
    db.commit()
    return RedirectResponse(url="/", status_code=303)

@app.post("/remove_participant")
def remove_participant(
    activity_id: int = Form(...),
    member_id: int = Form(...),
    user: str = Depends(require_auth), db: Session = Depends(get_db)
):
    activity = db.query(Activity).filter(Activity.id == activity_id).first()
    if not activity:
        return RedirectResponse(url="/", status_code=303)
        
    record = db.query(ActivityRecord).filter(
        ActivityRecord.activity_id == activity_id,
        ActivityRecord.member_id == member_id
    ).first()
    
    if record:
        fund = get_op_fund(db)
        # 如果活動已經結算 (is_finalized == 1)，則是最後追加，這時需要退款！
        if activity.is_finalized == 1:
            member = record.member
            member.balance += record.deducted_amount
            
            # 還原維運金
            maintenance_fee = int(get_setting(db, "maintenance_fee", "10"))
            max_fee_cap = int(get_setting(db, "max_fee_cap", "100"))
            temp_member_fee = int(get_setting(db, "temp_member_fee", "100"))
            
            # 重新計算原費用
            old_total_people = activity.total_people
            if old_total_people > 0:
                old_calculated_reg_fee = int((activity.court_fee + activity.ball_fee) / old_total_people) + maintenance_fee
                old_reg_fee = min(old_calculated_reg_fee, max_fee_cap)
                if member.member_type == 'temporary':
                    fund.balance -= (temp_member_fee - old_reg_fee)
                else:
                    if old_calculated_reg_fee > max_fee_cap:
                        fund.balance += (old_calculated_reg_fee - max_fee_cap)
                    fund.balance -= maintenance_fee
            
            # 刪除餘額變動紀錄中相關紀錄
            db.query(BalanceHistory).filter(
                BalanceHistory.member_id == member_id,
                BalanceHistory.description == f"活動追加扣款 - {activity.activity_date}"
            ).delete()
            
            activity.total_people -= 1
            # 重新計算球錢
            new_balls = activity.total_people // 2
            ball_price_per_tube = int(get_setting(db, "ball_price_per_tube", "600"))
            balls_per_tube = int(get_setting(db, "balls_per_tube", "12"))
            ball_unit_price = int(ball_price_per_tube / balls_per_tube)
            activity.ball_fee = new_balls * ball_unit_price
        else:
            # 未結算的活動：只扣減出席人數即可
            activity.total_people -= 1
            
        db.delete(record)
        db.commit()
        
    return RedirectResponse(url="/", status_code=303)

@app.post("/recharge")
def recharge(member_id: int = Form(...), amount: int = Form(...), user: str = Depends(require_auth), db: Session = Depends(get_db)):
    # 檢查儲值金是否為 100 的倍數
    if amount % 100 != 0:
        return {"error": "儲值金額必須為 100 的倍數"}
    
    member = db.query(Member).filter(Member.id == member_id).first()
    if member:
        member.balance += amount
        db.add(BalanceHistory(
            member_id=member.id,
            amount_changed=amount,
            description="儲值金存入"
        ))
        db.commit()
    return RedirectResponse(url="/", status_code=303)

@app.get("/members")
def list_members(request: Request, user: str = Depends(require_auth), db: Session = Depends(get_db)):
    members = db.query(Member).all()
    settings = {"system_name": get_setting(db, "system_name", "羽球管理系統")}
    return templates.TemplateResponse(
        request=request,
        name="members.html",
        context={"members": members, "settings": settings}
    )

@app.get("/members/{member_id}")
def member_detail(member_id: int, request: Request, user: str = Depends(require_auth), db: Session = Depends(get_db)):
    member = db.query(Member).filter(Member.id == member_id).first()
    if not member:
        return RedirectResponse(url="/members", status_code=303)
    history = db.query(BalanceHistory).filter(BalanceHistory.member_id == member_id).order_by(BalanceHistory.timestamp.desc()).all()
    settings = {"system_name": get_setting(db, "system_name", "羽球管理系統")}
    return templates.TemplateResponse(
        request=request,
        name="member_detail.html",
        context={"member": member, "history": history, "settings": settings}
    )

@app.post("/members/{member_id}/adjust_balance")
def adjust_balance(
    member_id: int,
    amount: int = Form(...),
    description: str = Form(...),
    user: str = Depends(require_auth), db: Session = Depends(get_db)
):
    member = db.query(Member).filter(Member.id == member_id).first()
    if member:
        old_balance = member.balance
        member.balance = amount
        db.add(BalanceHistory(
            member_id=member_id,
            amount_changed=amount - old_balance,
            description=f"手動調整餘額: {description}"
        ))
        db.commit()
    return RedirectResponse(url=f"/members/{member_id}", status_code=303)

@app.post("/members/{member_id}/edit")
def edit_member(member_id: int, name: str = Form(...), household: str = Form(...), member_type: str = Form(...), user: str = Depends(require_auth), db: Session = Depends(get_db)):
    member = db.query(Member).filter(Member.id == member_id).first()
    if member:
        member.name = name
        member.household = household
        member.member_type = member_type
        db.commit()
    return RedirectResponse(url="/", status_code=303)

@app.post("/members/{member_id}/delete")
def delete_member(member_id: int, user: str = Depends(require_auth), db: Session = Depends(get_db)):
    member = db.query(Member).filter(Member.id == member_id).first()
    if member:
        db.query(ActivityRecord).filter(ActivityRecord.member_id == member_id).delete()
        db.query(BalanceHistory).filter(BalanceHistory.member_id == member_id).delete()
        db.delete(member)
        db.commit()
    return RedirectResponse(url="/", status_code=303)

@app.get("/history/{activity_id}/edit")
def edit_history_page(activity_id: int, request: Request, user: str = Depends(require_auth), db: Session = Depends(get_db)):
    activity = db.query(Activity).filter(Activity.id == activity_id).first()
    if not activity:
        return RedirectResponse(url="/history", status_code=303)
    members = db.query(Member).all()
    settings = {"system_name": get_setting(db, "system_name", "羽球管理系統")}
    # 獲取當前參與者 ID 列表
    active_participant_ids = [r.member_id for r in activity.records]
    return templates.TemplateResponse(
        request=request,
        name="edit_history.html",
        context={
            "activity": activity,
            "members": members,
            "active_participant_ids": active_participant_ids,
            "settings": settings
        }
    )

@app.post("/history/{activity_id}/edit")
def edit_history_activity(
    activity_id: int,
    activity_date: date = Form(...),
    court_fee: int = Form(...),
    attendees: list[int] = Form([]),
    user: str = Depends(require_auth), db: Session = Depends(get_db)
):
    activity = db.query(Activity).filter(Activity.id == activity_id).first()
    if not activity:
        return RedirectResponse(url="/history", status_code=303)
        
    fund = get_op_fund(db)
    maintenance_fee = int(get_setting(db, "maintenance_fee", "10"))
    max_fee_cap = int(get_setting(db, "max_fee_cap", "100"))
    temp_member_fee = int(get_setting(db, "temp_member_fee", "100"))
    
    # 1. 還原之前所有會員的餘額與維運金
    old_total_people = activity.total_people
    if old_total_people > 0:
        old_calculated_reg_fee = int((activity.court_fee + activity.ball_fee) / old_total_people) + maintenance_fee
        old_reg_fee = min(old_calculated_reg_fee, max_fee_cap)
        
        for record in activity.records:
            member = record.member
            if member:
                # 還原會員餘額
                member.balance += record.deducted_amount
                # 還原維運金
                if member.member_type == 'temporary':
                    fund.balance -= (temp_member_fee - old_reg_fee)
                else:
                    if old_calculated_reg_fee > max_fee_cap:
                        fund.balance += (old_calculated_reg_fee - max_fee_cap)
                    fund.balance -= maintenance_fee
                    
                # 刪除舊的餘額變動紀錄中相關紀錄
                db.query(BalanceHistory).filter(
                    BalanceHistory.member_id == member.id,
                    BalanceHistory.description == f"活動扣款 - {activity.activity_date}"
                ).delete()
            
    # 2. 刪除所有舊的 ActivityRecord
    db.query(ActivityRecord).filter(ActivityRecord.activity_id == activity_id).delete()
    
    # 3. 更新活動基本資料
    activity.activity_date = activity_date
    activity.court_fee = court_fee
    
    # 4. 重新計算費用與扣除餘額並加入新的 ActivityRecord
    total_people = len(attendees)
    if total_people > 0:
        new_balls = total_people // 2
        ball_price_per_tube = int(get_setting(db, "ball_price_per_tube", "600"))
        balls_per_tube = int(get_setting(db, "balls_per_tube", "12"))
        ball_unit_price = int(ball_price_per_tube / balls_per_tube) # 50
        ball_fee = new_balls * ball_unit_price
        
        calculated_reg_fee = int((court_fee + ball_fee) / total_people) + maintenance_fee
        reg_fee = min(calculated_reg_fee, max_fee_cap)
        
        activity.ball_fee = ball_fee
        activity.total_people = total_people
        
        for m_id in attendees:
            member = db.query(Member).filter(Member.id == m_id).first()
            if not member:
                continue
                
            if member.member_type == 'temporary':
                fee = temp_member_fee
                fund.balance += (temp_member_fee - reg_fee)
            else:
                fee = reg_fee
                if calculated_reg_fee > max_fee_cap:
                    fund.balance -= (calculated_reg_fee - max_fee_cap)
                fund.balance += maintenance_fee
                
            member.balance -= fee
            
            # 直接在此處設定 deducted_amount，100% 準確！
            record = ActivityRecord(activity_id=activity_id, member_id=m_id, deducted_amount=fee)
            db.add(record)
            
            # 寫入新變動歷史
            db.add(BalanceHistory(
                member_id=member.id,
                amount_changed=-fee,
                description=f"活動扣款 - {activity.activity_date}"
            ))
    else:
        activity.ball_fee = 0
        activity.total_people = 0
            
    db.commit()
    return RedirectResponse(url="/history", status_code=303)


@app.post("/add_activity")
async def add_activity(
    request: Request,
    activity_date: date = Form(...),
    court_fee: int = Form(...),
    ball_fee: int = Form(...),
    db: Session = Depends(get_db)
):
    form_data = await request.form()
    attendee_ids = form_data.getlist("attendees")
    attendee_ids = [int(i) for i in attendee_ids]
    total_people = len(attendee_ids)
    
    if total_people == 0:
        return RedirectResponse(url="/", status_code=303)
    
    # 建立活動紀錄 (預設為報名中 is_finalized=0)
    new_activity = Activity(
        activity_date=activity_date, 
        court_fee=court_fee, 
        ball_fee=ball_fee, 
        total_people=total_people,
        is_finalized=0
    )
    db.add(new_activity)
    db.commit()
    db.refresh(new_activity)
    
    # 讀取動態設定值
    maintenance_fee = int(get_setting(db, "maintenance_fee", "10"))
    max_fee_cap = int(get_setting(db, "max_fee_cap", "100"))
    temp_member_fee = int(get_setting(db, "temp_member_fee", "100"))
    
    # 核心規則：常規會員費用計算
    # ((場地費 + 球錢) / 參與者) + 維運費
    calculated_reg_fee = int((court_fee + ball_fee) / total_people) + maintenance_fee
    reg_fee = min(calculated_reg_fee, max_fee_cap)
    
    fund = get_op_fund(db)
    attendees = db.query(Member).filter(Member.id.in_(attendee_ids)).all()
    
    for member in attendees:
        if member.member_type == 'temporary':
            fee = temp_member_fee
            # 規則 7：臨時會員多出的部分挹注於維運金
            fund.balance += (temp_member_fee - reg_fee)
        else:
            fee = reg_fee
            # 規則 4：如果 calculated_reg_fee > 100, 差額由維運金補助
            if calculated_reg_fee > max_fee_cap:
                fund.balance -= (calculated_reg_fee - max_fee_cap)
            # 每位常規會員的維運費 (10元) 進入基金
            fund.balance += maintenance_fee
        
        member.balance -= fee
        record = ActivityRecord(
            activity_id=new_activity.id,
            member_id=member.id,
            deducted_amount=fee
        )
        db.add(record)
    
    db.commit()
    return RedirectResponse(url="/", status_code=303)

@app.post("/finalize_activity/{activity_id}")
def finalize_activity(activity_id: int, user: str = Depends(require_auth), db: Session = Depends(get_db)):
    activity = db.query(Activity).filter(Activity.id == activity_id).first()
    if not activity or activity.is_finalized == 1:
        return RedirectResponse(url="/", status_code=303)
        
    ball_fee, calculated_reg_fee, reg_fee, total_people = calculate_activity_fees(db, activity)
    if total_people == 0:
        return RedirectResponse(url="/", status_code=303)
        
    activity.ball_fee = ball_fee
    activity.total_people = total_people
    
    maintenance_fee = int(get_setting(db, "maintenance_fee", "10"))
    max_fee_cap = int(get_setting(db, "max_fee_cap", "100"))
    temp_member_fee = int(get_setting(db, "temp_member_fee", "100"))
    
    fund = get_op_fund(db)
    
    for record in activity.records:
        member = record.member
        if member.member_type == 'temporary':
            fee = temp_member_fee
            # 規則 7：臨時會員多出的部分挹注於維運金
            fund.balance += (temp_member_fee - reg_fee)
        else:
            fee = reg_fee
            # 規則 4：如果 calculated_reg_fee > 100, 差額由維運金補助
            if calculated_reg_fee > max_fee_cap:
                fund.balance -= (calculated_reg_fee - max_fee_cap)
            # 每位常規會員的維運費 (10元) 進入基金
            fund.balance += maintenance_fee
            
        member.balance -= fee
        record.deducted_amount = fee
        
        # 紀錄餘額變動歷史
        db.add(BalanceHistory(
            member_id=member.id,
            amount_changed=-fee,
            description=f"活動扣款 - {activity.activity_date}"
        ))
        
    activity.is_finalized = 1
    db.commit()
    return RedirectResponse(url="/", status_code=303)

@app.get("/export_excel")
def export_excel(user: str = Depends(require_auth), db: Session = Depends(get_db)):
    # 1. 建立一個全新的 openpyxl Workbook
    wb = openpyxl.Workbook()
    
    # 2. 獲取資料
    members = db.query(Member).all()
    activities = db.query(Activity).order_by(Activity.activity_date.desc()).all()
    
    # --- 樣式設定 ---
    # 標題字型 (11pt, 粗體, 白色字)
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    # 標題填充 (湖水綠, 與系統配色一致)
    header_fill = PatternFill(start_color="006A60", end_color="006A60", fill_type="solid")
    # 對齊方式
    center_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    left_align = Alignment(horizontal="left", vertical="center", wrap_text=True)
    right_align = Alignment(horizontal="right", vertical="center")
    
    # 框線
    thin_side = Side(border_style="thin", color="D9D9D9")
    thin_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    
    # 讀取動態設定值
    maintenance_fee = int(get_setting(db, "maintenance_fee", "10"))
    max_fee_cap = int(get_setting(db, "max_fee_cap", "100"))

    # --- 工作表 1：會員名單與餘額 ---
    ws_mem = wb.active
    ws_mem.title = "會員名單與餘額"
    headers_mem = ["會員ID", "姓名", "會員類型", "目前儲值餘額"]
    ws_mem.append(headers_mem)
    
    for member in members:
        mem_type_str = "常規會員" if member.member_type == "regular" else "臨時會員"
        ws_mem.append([member.id, member.name, mem_type_str, member.balance])

    # --- 其餘工作表：每個活動一頁 ---
    seen_dates = {}
    for act in activities:
        base = act.activity_date.strftime("%Y-%m-%d") if act.activity_date else f"act{act.id}"
        if base in seen_dates:
            seen_dates[base] += 1
            date_str = f"{base}_{seen_dates[base]}"
        else:
            seen_dates[base] = 1
            date_str = base
        ws = wb.create_sheet(title=date_str)

        # Header row with summary info
        ws.append(["活動日期", date_str, "場地費", act.court_fee, "球錢", act.ball_fee, "總費用", act.court_fee + act.ball_fee, "出席人數", act.total_people])
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=10)
        ws["A1"] = f"活動日期：{date_str}"
        ws["A1"].font = Font(name="Calibri", size=12, bold=True, color="006A60")
        ws.row_dimensions[1].height = 28

        # formula description row
        divisor = act.total_people if act.total_people else 1
        calculated_reg_fee = int((act.court_fee + act.ball_fee) / divisor) + maintenance_fee
        reg_fee = min(calculated_reg_fee, max_fee_cap)
        formula_desc = f"分攤公式：((場地{act.court_fee}+球{act.ball_fee})/{act.total_people or 1})+{maintenance_fee}={calculated_reg_fee}, 取 min={reg_fee}"
        ws.append([formula_desc])
        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=10)
        ws["A2"].font = Font(name="Calibri", size=10, italic=True, color="666666")
        ws.row_dimensions[2].height = 22

        # Column headers (data table)
        ws.append(["姓名", "會員類型", "扣款金額", "扣款後餘額"])
        for cell in ws[3]:
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = center_align
            cell.border = thin_border
        ws.row_dimensions[3].height = 26

        # Data rows
        for record in act.records:
            member = record.member
            if member:
                mem_type = "常規" if member.member_type == "regular" else "臨時"
                ws.append([member.name, mem_type, record.deducted_amount, member.balance])
            else:
                ws.append(["未知", "未知", record.deducted_amount, 0])

        # Style data rows
        for row in range(4, ws.max_row + 1):
            ws.row_dimensions[row].height = 22
            for col in range(1, ws.max_column + 1):
                cell = ws.cell(row=row, column=col)
                cell.border = thin_border
                cell.font = Font(name="Calibri", size=10)
                if isinstance(cell.value, (int, float)):
                    cell.alignment = right_align
                    if ws.cell(row=3, column=col).value in ["扣款金額", "扣款後餘額"]:
                        cell.number_format = '"$"#,##0'
                else:
                    cell.alignment = left_align

        # Auto-width
        for col_letter in ["A", "B", "C", "D"]:
            max_len = 0
            for row_num in range(1, ws.max_row + 1):
                cell = ws[f"{col_letter}{row_num}"]
                val_str = str(cell.value or '')
                cell_len = sum(2 if ord(char) > 127 else 1 for char in val_str)
                if cell_len > max_len:
                    max_len = cell_len
            ws.column_dimensions[col_letter].width = max(max_len + 4, 12)

    # --- 美化會員工作表 ---
    for cell in ws_mem[1]:
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = center_align
        cell.border = thin_border
    ws_mem.row_dimensions[1].height = 28
    for row in range(2, ws_mem.max_row + 1):
        ws_mem.row_dimensions[row].height = 22
        for col in range(1, ws_mem.max_column + 1):
            cell = ws_mem.cell(row=row, column=col)
            cell.border = thin_border
            cell.font = Font(name="Calibri", size=10)
            if isinstance(cell.value, (int, float)):
                cell.alignment = right_align
                if ws_mem.cell(row=1, column=col).value == "目前儲值餘額":
                    cell.number_format = '"$"#,##0'
            else:
                cell.alignment = left_align
    for col in ws_mem.columns:
        max_len = 0
        col_letter = openpyxl.utils.get_column_letter(col[0].column)
        for cell in col:
            val_str = str(cell.value or '')
            cell_len = sum(2 if ord(char) > 127 else 1 for char in val_str)
            if cell_len > max_len:
                max_len = cell_len
        ws_mem.column_dimensions[col_letter].width = max(max_len + 4, 10)
            
    # 3. 儲存至 memory 串流
    file_stream = io.BytesIO()
    wb.save(file_stream)
    file_stream.seek(0)
    
    # 4. 回傳串流檔案
    filename = f"badminton_export_{date.today().strftime('%Y%m%d')}.xlsx"
    return StreamingResponse(
        file_stream,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )

@app.post("/update_system_settings")
def update_system_settings(
    system_name: str = Form(...),
    default_court_fee: int = Form(...),
    ball_price_per_tube: int = Form(...),
    balls_per_tube: int = Form(...),
    maintenance_fee: int = Form(...),
    max_fee_cap: int = Form(...),
    temp_member_fee: int = Form(...),
    low_balance_threshold: int = Form(...),
    user: str = Depends(require_auth), db: Session = Depends(get_db)
):
    settings_dict = {
        "system_name": system_name,
        "default_court_fee": str(default_court_fee),
        "ball_price_per_tube": str(ball_price_per_tube),
        "balls_per_tube": str(balls_per_tube),
        "maintenance_fee": str(maintenance_fee),
        "max_fee_cap": str(max_fee_cap),
        "temp_member_fee": str(temp_member_fee),
        "low_balance_threshold": str(low_balance_threshold),
    }
    for k, v in settings_dict.items():
        setting = db.query(Setting).filter(Setting.key == k).first()
        if setting:
            setting.value = v
        else:
            db.add(Setting(key=k, value=v))
    db.commit()
    return RedirectResponse(url="/settings", status_code=303)

@app.post("/update_initial_balances")
async def update_initial_balances(
    request: Request,
    op_fund_init: int = Form(...),
    db: Session = Depends(get_db)
):
    form_data = await request.form()
    # 更新維運金
    fund = get_op_fund(db)
    fund.balance = op_fund_init
    
    # 更新會員餘額
    for key, value in form_data.items():
        if key.startswith("bal_"):
            member_id = int(key.split("_")[1])
            member = db.query(Member).filter(Member.id == member_id).first()
            if member:
                member.balance = int(value)
                
    db.commit()
    return RedirectResponse(url="/settings", status_code=303)

@app.post("/bulk_init_balances")
def bulk_init_balances(data: str = Form(...), user: str = Depends(require_auth), db: Session = Depends(get_db)):
    # 格式：姓名,餘額\n姓名,餘額
    lines = data.strip().split('\n')
    for line in lines:
        if ',' not in line: continue
        name, balance = line.split(',')
        member = db.query(Member).filter(Member.name == name.strip()).first()
        if member:
            member.balance = int(balance.strip())
    db.commit()
    return RedirectResponse(url="/settings", status_code=303)
