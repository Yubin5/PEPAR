![PEPAR 메인 화면과 arXiv 논문 번역](docs/preview-main.png)
![PEPAR 웹 설정 화면과 PDF 번역](docs/preview-features.png)

# PEPAR

## 프로젝트 소개

> 로컬 LLM을 활용한 웹·PDF·이미지·텍스트 번역 레이어

- arxiv 등지에 배포된 논문과 같은 영문 자료를 번역을 해야할 때가 있었음.
- 웹사이트 부문은 기존 사용하던 papago가 현재 일부 유료 서비스로 전환되었음.
- 크롬 자체 번역은 맥락을 무시하며 번역의 질을 낮추는 체감이 있었음.
- 상용 LLM들은, 정책상 번역을 거부하거나, 토큰량 제한으로 낮은 품질을 보여주었음.
- 이에 대한 대안으로 로컬 LLM 사용을 시도해 극복하고자 하는 시도.
- 로컬 LLM의 장점 중 하나인, 비용 문제에서 자유로운 특징을 활용하고자 함.

## 구조

![프로그램 구조도](docs/architecture.png)
![문서 번역 실행 흐름도](docs/pipeline.png)


- 백엔드: Python 3.11, Flask, requests, BeautifulSoup + lxml
- LLM: 사용자 개인의 LLM 서버 활용 요망
- OCR(선택): 별도 `ocr-server`(RapidOCR / PP-OCRv5)를 HTTP로 연동. 미지원 언어나 인식이 잘 안 되는 경우엔 비전 모델로 넘김
- 저장: DB 없이 파일 캐시 (모델별 번역 HTML, 메타, 체크포인트, 웹 설정)
- 운영: 웹 서버 형태로 운영

## 과제

- [x] 로컬 LLM 서버(Ollama -> llama server) 정비
- [x] 핵심 기능 구현 계획 수립 및 구현
  - [x] 웹페이지 크롤링 및 브라우저 저장 HTML/MHTML 직접 업로드 번역
  - [x] 로컬 대형 텍스트 모델이 번역하기 좋은 크기로 슬라이싱
  - [x] arxiv 논문 번역 테스트
  - [x] 로컬 대형 텍스트 모델 선택 버튼
  - [x] 번역한 문서 검색하여 찾기
  - [x] 번역중인 문서 작업 진행도 표시(ETA, 큐 상태)
  - [x] 실패 블록만 재번역, 번역 문서 삭제
  - [x] (개인 운영)systemd 서비스 등록
  - [x] OCR 활용한 I2T 기능 (외부 OCR 서버 연동 + 미지원 언어 비전 모델 전환)
  - [x] 원문·번역 언어 선택
  - [x] llama.cpp·OCR 연동과 포트 설정을 담을 config.toml 및 웹 설정 페이지
  - [x] PDF 문단 구조 및 수식 보호 개선
  - [x] 보안 수단 검토

- [x] 배포
  - [x] 소스코드
  - [x] docker container
  - [x] 테스트

## 실행 방법

필요한 것: Python 3.11+, llama.cpp 서버(OpenAI 호환 API). 이미지나 스캔 PDF는 별도 `ocr-server`를 붙이거나 gemma4 같은 비전 모델을 쓰면 됩니다.

```bash
pip install -r requirements.txt
python pepar/app.py                   # http://127.0.0.1:8000
```

외부 OCR 서버를 같이 쓰려면 아래처럼 따로 띄운 뒤 설정에서 주소를 넣으면 됩니다.

```bash
cd ocr-server
pip install -r requirements.txt
python server.py                      # http://127.0.0.1:8780
```

설정은 `config.toml`을 수정하거나 실행 후 `/settings` 페이지에서 바꿀 수 있습니다.

### Docker

```bash
git clone https://github.com/Yubin5/PEPAR.git
cd PEPAR
docker compose up -d                  # http://127.0.0.1:8000
docker compose --profile ocr up -d    # OCR 서버(8780)까지 같이 실행
```

설정은 `config.toml`이나 `/settings` 페이지에서 바꿀 수 있습니다.

---

## 주차별 기록

### 1주차(2026-09-02 ~ 2026-09-09)

<br>

- 이번 주에 한 일:
  - 챗봇 프로젝트 대비 개인 서버 정비
    - Ollama Gemma4 12b, 26b 세팅 및 api 호출 테스트.
    - 보안상 tailscale 네트워크로만 연결(추후 임시 포트포워딩 & 개방 등 방안 고려)
  - github 레포 관리
- 새롭게 알게 된 것:
  - 로컬 ai의 활용 방안 탐색:
    - 프라이버시, 폐쇄망 환경 적합성 보안, 토큰 비용 등.
    - RAG 등의 단점 보완할 기법 탐색
- 어려웠던 점:
  - 인텔 gpu 특유의 호환성 문제
- 다음 주에 할 일:
  - Gemma4 e2b, e4b 추가 적재 
  - 서버 환경 고려하여 올릴 수 있는 모델 추가 탐색

<br>

### 2주차(2026-09-09 ~ 2026-09-16)

- 이번 주에 한 일:
  - llama server 구축(Ollama에서 전환)
  - 서버 환경 정리(용량 확보, H/W 정비 등)
  - 주제 탐색 및 선정(로컬 LLM 활용 논문 번역도구)
- 새롭게 알게 된 것:
  - 로컬 LLM의 장단점(비용, 프라이버시 / 구축 비용)
- 어려웠던 점:
  - 주제 발산
- 다음 주에 할 일:
  - 실제 구현 착수

<br>

### 3주차(2026-09-16 ~ 2026-09-23)

- 이번 주에 한 일:
  - 슬라이싱하여 html 문서 번역 품질 테스트. 백엔드 위주 개발
  - 본 목적대로 arxiv 논문에서 번역 품질 확보
- 새롭게 알게 된 것:
  - LLM에서 KV캐시의 관리
  - Dense와 MoE의 개념
  - H/W 한계 내에서 가동가능한 LLM(ARC B50 16GB -> Dense 14B 이하 & MoE 35B 이하)
- 어려웠던 점:
  - 서버 RAM 한계로 인해 각종 서비스 최적화
  - 번역 중 서버 메모리 부족(OOM)으로 서비스가 강제 종료됨
    - llama-server의 프롬프트 캐시(cache-ram, 기본 8GB)가 원인, 1GB로 제한해 해결
- 다음 주에 할 일:
  - UX/UI 다듬기

<br>

### 4주차(2026-09-23 ~ 2026-09-30)

- 이번 주에 한 일:
  - 프런트엔드 구현 UX/UI 다듬기
  - tailscale 네트워크 상으로만 개방하여 테스트
- 새롭게 알게 된 것:
  - HTML 파싱과 번역 단위 설계: 수식·링크를 태그로 보호하고 번역 후 복원
  - 프롬프트 형식의 영향: 번역과정에서 처리하는 임의 기호(`⟦0⟧`)는 모델이 괄호로 착각 → HTML 태그 형식(`<t0>`)으로 바꿔 해결
  - 제약 디코딩: JSON 스키마를 강제해 출력 형식 오류 제거
  - thinking 모드 끄기만으로 요청 시간 150초 → 13초
- 어려웠던 점:
  - 웹페이지를 가져와 다시 띄우는 방식의 한계: JS 렌더링, CORS, 봇 차단(Cloudflare), 로그인 페이지
- 다음 주에 할 일:
  - html 페이지 본문 번역이 아닌 단순 번역기 역할로도 확장 시도
  - 한국어로 국한하지 않고 번역
  - repo에서 (비공개)배포

<br>

### 5주차 초과(2026-09-30 ~ 2026-10-26)

- 진행 사항:
  - 프런트엔드 다듬기(이미지 가독성 등)
  - 재번역 편의성(모델 변경)
  - 도커 패키징하여 배포 준비
- 어려웠던 점:
  - 일정 조율, 보안 관련 검토
  - git 사용 미숙
- 아쉬웠던 점:
  - 이미지 번역 완성도
  - 번역 언어 선택 기능 빠짐
  - 파비콘 제작
 
### 2026-10-26 ~

- 진행한 사항:
  - 도커 재패키징, 미흡했던 부분들 보완
  - 비밀번호 옵션 추가
  - PDF 및 텍스트 번역 기능 추가
  - 기타 서버 유지보수
  - 다른 환경에서 테스트
    - WSL Debian13, 3060 laptop(6GB VRAM)
- 어려웠던 점:
  - 첫 docker 컨테이너 패키징 및 배포. 이에 따른 어려움
  - PDF 번역 품질
- 추후 진행 사항:
  - OCR 기능에 특화한 모델을 별도로 선택하여 번역하는, 번역 기능과 별개의 고급 모델 선택 기능 고려

<br>

### 2026-12-14 ~ 12-15 (Intel Arc Pro B50 추론 최적화)

- 진행한 사항:
  - `llama.cpp`를 `bmg-g21` AOT 타겟으로 빌드하고 `flash-attn`, `q8_0` KV 캐시 적용
  - 하이브리드 CPU(6P+8E)의 물리 코어 14개 고정(`threads=14`, `cpu-mask=0xff555`)으로 CPU MoE 오프로드 대역폭 확보 (`gemma4-26b-a4b` 29.3 → 32.8 t/s)
  - VRAM 추가 사용 없는 `ngram-mod` 추측 디코딩 적용 (반복·요약·번역 구간에서 `gemma4-12b` 24.5 → 31.5 t/s, `gemma4-26b-a4b` 33.1 → 38.6 t/s)
  - 호스트 구버전 드라이버(`25.18 / IGC 2.11`) 제약을 피하기 위해 Ubuntu 26.04 기반 컨테이너로 최신 `compute-runtime 26.40 / IGC 2.42 / Level Zero 1.34 + oneAPI 2026.2 + oneDNN 2026.1` 구성
  - `GGML_SYCL_ENABLE_DNN=0`(oneMKL GEMM 유지) + `GGML_SYCL_FA_ONEDNN=1`(oneDNN fused SDPA) + `GGML_SYCL_ENABLE_GRAPH=1` 조합으로 전환
    - 가용 VRAM `+854MB` 확장, `gemma4-12b` 기준 프롬프트 처리 `pp2048` +4.2%(`776.9 → 809.5 t/s`) · `pp4096 @ d8192` +5.4% · 생성 `25.73 t/s`
    - `gemma4-e2b` 기준 `pp2048` +9.9%(`6249 → 6869 t/s`) · 생성 `96.5 t/s`
- 확인한 점:
  - `gemma4-12b` 단독 생성은 이미 Arc Pro B50의 GDDR6 대역폭(224 GB/s) 실전 한계(~95%) 근처라, 범용 소프트웨어 튜닝은 사실상 한계치에 도달했음을 확인

<br>

### 2026-12-20

- 진행한 사항:
  - 외부 OCR 서버(RapidOCR / PP-OCRv5) 추가 및 API 연동
    - OCR이 지원하지 않는 원문 언어이거나 자동 감지에서 인식률이 떨어지면 비전 모델로 넘어가게 처리
  - 웹 설정 페이지(`/settings`)를 만들어 LLM·OCR 주소와 폴백 모델을 바로 바꿀 수 있게 함
  - 번역 전 원문 언어 / 번역할 언어 선택 기능 추가
  - PDF 문단 구조 개선(들여쓰기 문단, 인라인 수식 줄, 목록·참고문헌, 표, 2단 읽기 순서) 및 수식 번역 방지
  - 길어진 `app.py`, `translator.py` 등을 기능별 모듈과 정적 파일로 분리해 정리
  - 봇 차단·로그인·JS 렌더링 사이트를 우회할 수 있도록 브라우저 저장 HTML/MHTML(`.html`, `.htm`, `.mhtml`) 직접 업로드 번역 추가 (MHTML CSS·이미지 인라인, 인라인 이벤트 제거 및 `CSP: sandbox` 서빙)

---

## 참고 자료

- Claude 대화 세션
- llama.cpp: https://github.com/ggml-org/llama.cpp
- RapidOCR: https://github.com/RapidAI/RapidOCR
- 프롬프트 캐시(cache-ram) 관련: https://github.com/ggml-org/llama.cpp/pull/16391
- arXiv HTML (LaTeXML 변환): https://info.arxiv.org/about/accessible_HTML.html
