# 서울 실시간 혼잡도 대시보드 (지능사물인터넷 기말 프로젝트)

서울시 실시간 도시데이터(citydata) Open API로 주요 지역의 인구·혼잡도·성별/연령·예측·기온을
10분마다 수집·저장하고, 가공한 정보(추세, 가장 한산한 시간, 방문 추천, 지역 순위)를
웹페이지로 제공합니다.

## 과제 요구사항 대응
| 요구사항 | 구현 |
|---|---|
| 실시간 데이터 측정 (Open API) | `app.py` 수집 스레드가 citydata API를 10분마다 호출 → SQLite 저장 |
| 인터넷 어디서나 접속 (AWS) | Flask + gunicorn을 EC2에 배포, 퍼블릭 IP/도메인으로 접속 |
| 가점: 차별화된 실시간 데이터 | 인구뿐 아니라 혼잡 등급·성별·연령·상주/비상주·예측·기온을 함께 활용, 6개 지역 동시 수집 |
| 가점: 가공 정보의 유용성 | `build_insight()` — 추세(증가/감소), 예측 기반 가장 한산한 시간, 누적 데이터 시간대 패턴, 행동 추천 |
| 가점: 웹 사용 편의성 | 지역 탭, 모바일 반응형, 1분 자동 갱신, 지역 순위 클릭 이동 |

## 로컬 실행
```bash
python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
export SEOUL_API_KEY=발급받은키                      # Windows: set SEOUL_API_KEY=...
python app.py                                       # http://localhost:8000
```
첫 수집은 서버 시작 직후 실행되며, 이후 10분마다 갱신됩니다.

## AWS EC2 배포
1. EC2 생성: Ubuntu 22.04, t3.micro(프리티어), **보안 그룹 인바운드에 HTTP(80) 0.0.0.0/0 + SSH(22) 내 IP** 허용
2. 접속 후 설치
   ```bash
   sudo apt update && sudo apt install -y python3-venv git
   # 프로젝트 업로드(scp 또는 git clone) 후
   cd ~/seoul-crowd
   python3 -m venv venv && venv/bin/pip install -r requirements.txt
   cp .env.example .env && nano .env        # SEOUL_API_KEY 입력
   ```
3. 서비스 등록 (재부팅해도 자동 실행)
   ```bash
   sudo cp seoul-crowd.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now seoul-crowd
   sudo systemctl status seoul-crowd
   ```
4. 브라우저에서 `http://16.176.149.215` 접속

## API
- `GET /api/current?area=강남역` 현재값 + 인사이트
- `GET /api/history?area=강남역&hours=12` 최근 이력
- `GET /api/overview` 전 지역 현재 순위
- `GET /health` 상태 확인

## 보안 주의
기존 코드에 인증키가 직접 적혀 있었습니다. 코드·GitHub에 키를 올리지 말고 `.env`(환경변수)로만 관리하세요.
이미 공유했다면 서울 열린데이터광장에서 키를 재발급하는 것을 권장합니다.
