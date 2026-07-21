import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import main
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from main import app, get_db, Base
from fastapi.testclient import TestClient

# 使用記憶體資料庫
SQLALCHEMY_DATABASE_URL = "sqlite:///:memory:"

engine = create_engine(SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False})
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# 關鍵：覆蓋 main.py 的 Engine 與 SessionLocal，確保測試使用記憶體資料庫
main.engine = engine
main.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()

app.dependency_overrides[get_db] = override_get_db

@pytest.fixture(scope="session", autouse=True)
def setup_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)





@pytest.fixture
def client():
    return TestClient(app)

@pytest.fixture
def db_session():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()
        # 清除資料庫
        Base.metadata.drop_all(bind=engine)
        Base.metadata.create_all(bind=engine)
