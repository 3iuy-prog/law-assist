# 법령 기반 컴플라이언스 AI 어시스턴트

전자금융·개인정보·정보보호 규제(전자금융거래법·정보통신망법·신용정보법·개인정보보호법·위치정보법과 관련 고시, ISMS-P 등)에 대해
**근거 조문을 실제로 조회·검증해서** 답하는 컴플라이언스 어시스턴트입니다. 소송/판례 검색기가 아니라 **규제 준수 지원 도구**입니다.

핵심 원칙: **근거 없는 단정 금지 · 조문 지어내기 금지 · 시행일 정확성 · 계층(법령/고시/인증기준) 구분.**

---

## 구조

```mermaid
flowchart TB
    U["사용자 질의<br/>(대화형 Claude Code)"] --> S["/legal-answer 스킬<br/>(의도분류·검증·표준골격)"]
    S --> L1["법률·법령 (L1)"]
    S --> L2["행정규칙·고시 (L2)"]
    S --> L3["인증기준·가이드 (L3)"]

    L1 --> T1["legalize.py<br/>조문·개정이력·적용례"]
    L1 --> MCP["korean-law MCP<br/>실시간 원문·별표·판례"]
    L2 --> T4["admrule.py<br/>고시·세칙 조문"]
    L2 --> MCP
    L1 --> T5["compare.py<br/>신구대조표 엑셀"]
    L2 --> T5
    L3 --> T2["crossmap.py<br/>통제↔법령 매핑"]
    L3 --> T3["rag.py / kb_add.py<br/>PDF 지식베이스"]

    T1 --- V["vendor/legalize-kr<br/>(법령 Markdown+Git)"]
    T4 --- V2["vendor/admrule-kr<br/>(고시 Markdown+Git)"]
    T4 --- API["법제처 API<br/>(고시 부칙·별표)"]
    T3 --- KB["data/kb<br/>(RAG 인덱스)"]
```

데이터 계층은 **L1 법령**(legalize-kr/MCP) · **L2 행정규칙·고시**(admrule-kr/법제처 API/MCP) · **L3 인증기준·점검항목·가이드**(정형화 JSON + RAG)로 구성됩니다. 자세한 설명은 [docs/](docs/)를 참고해 주세요.

---

## 사용 방법

### STEP 0. 요구사항
- Python 3.10+ / Git / [Claude Code](https://claude.com/claude-code) CLI
- Node.js 18+ (`npx`) — 법령 MCP 서버 로컬 실행용 (STEP 3)
- (선택·권장) 법제처 Open API 인증키 — MCP 실시간 조회, 고시 부칙(조문별 시행일)·별표 확인용
- 디스크: 법령 약 1GB, 고시 약 1.2GB(선택), 의미검색 약 5GB(선택)

### STEP 1. 저장소 준비
```bash
git clone https://github.com/3iuy-prog/law-assist ~/workspace/law-assist && cd ~/workspace/law-assist
python3 -m pip install --user -r requirements.txt      # pypdf(RAG), openpyxl(신구대조표)
python3 -m pip install --user sentence-transformers    # (선택) RAG 의미검색 — 약 3GB + 모델 2.3GB
python3 -m pip install --user docling                  # (선택·권장) PDF → Markdown 변환(tools/pdf2md.py)
mkdir -p ~/.claude/skills && ln -s "$PWD/skills/legal-answer" ~/.claude/skills/legal-answer   # /legal-answer 스킬 전역 등록
ln -s "$PWD/skills/kb-table-verify" ~/.claude/skills/kb-table-verify                           # 변환 표 시각 대조 스킬
# Windows(관리자 권한 없이): New-Item -ItemType Junction -Path "$env:USERPROFILE\.claude\skills\<스킬>" -Target "<저장소>\skills\<스킬>"
# (선택·권장) poppler — Claude가 PDF 쪽을 이미지로 읽어 표를 대조(kb-table-verify). Windows: winget install oschwartz10612.Poppler / macOS: brew install poppler
echo "export COMPLIANCE_AI_HOME=\"$PWD\"" >> ~/.zshrc && source ~/.zshrc                              # 스킬이 저장소 도구를 찾는 경로 (bash면 ~/.bashrc)
```
> 스킬은 홈에 심볼릭 링크로 등록되므로 **어느 디렉터리에서 `claude`를 열어도** `/legal-answer`를 쓸 수 있습니다.
> 의미검색을 쓴다면 모델을 ONNX로 한 번 변환해 두면 첫 검색이 약 11초에서 3초로 줄고 메모리도 절반만 씁니다([docs/05-rag.md](docs/05-rag.md)). 첫 검색 뒤 모델은 15분 동안 메모리에 남아 다음 검색에 다시 쓰입니다.
> 스킬은 `COMPLIANCE_AI_HOME`로 저장소의 도구를 절대경로 호출합니다. 위 `echo` 줄이 clone 위치를 영구 등록하며, 미설정 시에는 스킬 링크의 실제 위치에서 저장소를 찾습니다.

### STEP 2. 법령·고시 데이터 받기
조문 조회와 개정이력·신구대조표에 쓰이는 법령 데이터입니다. 약 1GB(전체 Git 히스토리, 2026-11 기준)입니다.
```bash
git clone https://github.com/legalize-kr/legalize-kr vendor/legalize-kr
```
> `vendor/`는 용량이 커서 커밋되지 않습니다. 각자 clone 해 주세요.
> 이후 최신화는 자동입니다 — 도구가 실행할 때마다 원격 최신 여부를 확인해 맞춥니다(하루 1회, 즉시 갱신은 `python3 tools/legalize.py sync`).

고시·세칙(전자금융감독규정, 안전성 확보조치 기준 등) 조회와 고시 신구대조표를 쓰려면 행정규칙 저장소(약 1.2GB)도 받습니다(선택·권장, [docs/03](docs/03-legalize-integration.md)·[docs/08](docs/08-compare-table.md)).
```bash
git clone --no-checkout https://github.com/legalize-kr/admrule-kr vendor/admrule-kr
```

### STEP 3. 법령 MCP 연결 (실시간 원문 조회)
1. [법제처 Open API](https://open.law.go.kr/LSO/openApi/guideList.do)에서 회원가입 후 인증키(OC)를 발급받습니다.
2. 키를 환경변수로 등록합니다.
   ```bash
   echo 'export LAW_OC="발급받은_OC값"' > .env      # .env 는 .gitignore 됩니다
   source .env
   ```
   `admrule.py`·`compare.py`는 `.env`를 직접 읽습니다. 키가 없으면 고시의 조문별 시행일과 별표를 확인하지 못하고, 그 사실을 결과에 표시합니다.
3. 대화형 `claude`를 실행한 뒤 `korean-law` MCP를 **승인**합니다(최초 1회).
   ```bash
   claude
   # 프롬프트에서 korean-law 서버 승인
   claude mcp list      # korean-law 가 ✓ 인지 확인
   ```
   MCP 서버를 따로 띄울 필요는 없습니다 — `claude`가 [.mcp.json](.mcp.json)을 읽어 `npx`로 로컬에서 자동 실행·종료합니다(그래서 Node.js 필요).
> MCP 없이도 STEP 2의 데이터로 법령·고시 조문 조회는 가능합니다. MCP는 별표·판례 등 커버리지를 넓혀 줍니다. 설정 상세는 [docs/02-mcp-setup.md](docs/02-mcp-setup.md)를 참고해 주세요.

### STEP 4. 질문하기 (기본 사용)
대화형 `claude`에서 **/legal-answer** 스킬로 질문하시면 됩니다. 스킬이 근거 조회·검증·표준 형식을 강제합니다.
```
/legal-answer 개인정보보호법상 개인정보 유출 통지는 며칠 이내에 해야 하나?
/legal-answer '접근권한 최소화' 통제에 관련되는 법령과 ISMS-P 인증기준을 매핑해줘
/legal-answer 클라우드로 옮긴 고객상담 시스템의 제3자 리스크를 점검해줘 (개인정보 처리위탁 포함)
/legal-answer 퇴사한 직원 계정으로 고객 정보를 조회한 흔적이 나왔어. 신고해야 돼?
/legal-answer 개인정보보호법 2026-03-10 개정으로 뭐가 바뀌었고, 시행일별로 우리가 뭘 대응해야 하나?
/legal-answer 전자금융감독규정 올해 개정분 신구대조표를 엑셀로 만들어줘
```
질의 유형에 따라 자동으로 흐름이 갈립니다.

```mermaid
flowchart LR
    Q["/legal-answer 질의"] --> R{의도}
    R -->|규정 Q&A| A["법령 원문 조회<br/>→ 조·항·호 인용"]
    R -->|통제 매핑| B["crossmap.py<br/>→ 통제↔법령 표"]
    R -->|개정 영향| C["legalize.py analyze / compare.py<br/>→ 변경+대응 체크리스트·신구대조표"]
    R -->|문서 진단| D["rag.py search<br/>→ 기준 매칭+gap"]
    R -->|사고·신고| I["legalize.py + admrule.py<br/>→ 상황별 신고·통지+지금 할 일"]
    A & B & C & D & I --> V["검증·시행일 확인·참고고지"] --> O["표준 답변"]
```

### STEP 5. 안내서·점검기준을 지식베이스에 넣기 (L3)
**안내서 원문과 검색 인덱스는 저장소에 들어 있지 않습니다**(각 기관 저작물·대용량). 처음 받은 상태에서는 지식베이스가 비어 있으므로, 쓸 문서를 아래 방법으로 넣어 주세요. 스킬이 찾는 컬렉션 이름은 다음과 같습니다.

| 컬렉션 | 넣을 문서 |
|---|---|
| `isms` | ISMS-P 인증기준 안내서 |
| `sec_measures` | 개인정보의 안전성 확보조치 기준 안내서 |
| `isms_enhanced` | ISMS 강화 인증기준 행정예고안 |
| `third_party` | `python3 tools/third_party.py index`로 생성(저장소에 없는 협회·금감원 원문은 빠짐, [docs/07](docs/07-third-party-risk.md)) |

```bash
# URL에서 바로 (공식 출처 권장)
python3 tools/kb_add.py "<PDF_URL>" --collection <이름> --name <파일명.pdf>
# 로컬 PDF는 직접 인그레스트
python3 tools/pdf2md.py <파일.pdf>                       # (권장) 표·구조를 살린 md로 변환 + 원문 대조
python3 tools/rag.py ingest <파일.md> --collection <이름>  # md 대신 pdf를 바로 넣어도 됨
# 검색 확인
python3 tools/rag.py search "<질의>" --collection <이름> -k 5
```
> ⚠️ **최신 개정 반영본**인지 반드시 확인해 주세요(연도만 보고 옛 버전을 넣지 않도록 주의). 상세는 [docs/05-rag.md](docs/05-rag.md)를 참고해 주세요.

---

## 도구 직접 사용 (참고)

**법령·고시**

| 도구 | 용도 | 예시 |
|---|---|---|
| [tools/legalize.py](tools/legalize.py) | 법령 조문·개정이력·diff | `python3 tools/legalize.py show 개인정보보호법 --jo 29 --as-of "$(date +%F)"` |
| 〃 `addenda` | 조문의 적용례·경과조치(개정별 공포일·시행일) | `python3 tools/legalize.py addenda 개인정보보호법 --jo 34` |
| [tools/admrule.py](tools/admrule.py) | 고시·세칙 조문 조회·낱말 찾기·개정본 목록 | `python3 tools/admrule.py show 전자금융감독규정 --find 퇴직` |
| [tools/compare.py](tools/compare.py) | 신구대조표 엑셀(본칙·부칙·별표, 바뀐 낱말 강조) | `python3 tools/compare.py 전자금융감독규정 --from 2026-01-01` |

**인증기준·점검**

| 도구 | 용도 | 예시 |
|---|---|---|
| [tools/crossmap.py](tools/crossmap.py) | 통제↔법령 크로스매핑 | `python3 tools/crossmap.py by-law 개인정보보호법 --jo 29` |
| [tools/relations.py](tools/relations.py) | 인증기준의 관련 법규 자동 추출·역방향 조회 | `python3 tools/relations.py by-item 2.9.4` |
| [tools/third_party.py](tools/third_party.py) | IT업무 위탁 제3자 리스크 점검(항목·근거 원문·점검표) | `python3 tools/third_party.py list --type cloud,pinfo` |

**지식베이스(RAG)**

| 도구 | 용도 | 예시 |
|---|---|---|
| [tools/rag.py](tools/rag.py) | 지식베이스 검색(키워드+의미)·원문 보기 | `python3 tools/rag.py search "접속기록 보관" --collection isms` |
| [tools/kb_add.py](tools/kb_add.py) | URL→다운로드→인그레스트 | `python3 tools/kb_add.py "<url>" --collection fsec` |
| [tools/pdf2md.py](tools/pdf2md.py) | PDF → Markdown(표·쪽 표시 유지, 원문 대조) | `python3 tools/pdf2md.py data/kb_src/안내서.pdf` |
| [tools/kb_fix.py](tools/kb_fix.py) | 변환 md의 한 쪽을 검증된 교정본으로 교체(원본에 없는 단어 거부) | `python3 tools/kb_fix.py data/kb_src/안내서.md --page 96 --file 교정본.md --check` |
| [tools/onnx_embed.py](tools/onnx_embed.py) | 의미검색 모델을 ONNX로 변환(1회) | `python3 tools/onnx_embed.py export` |
| [tools/rag_eval.py](tools/rag_eval.py) | 검색 품질 평가 | `python3 tools/rag_eval.py --reuse` |

- `legalize.py`는 최신 공포본이 아직 시행 전이면 **⚠️ 시행예정본 경고**를 냅니다. 오늘 현행본은 `--as-of <오늘>`로 조회해 주세요.
- `admrule.py`는 기본값이 **오늘 시행 중인 본문**이며, 그 안에서 아직 시행 전인 조문은 부칙을 읽어 경고합니다.
- 두 도구는 실행 시 vendor 저장소를 자동으로 최신화합니다(하루 1회 확인, 생략은 `--no-sync`를 하위 명령 **앞에**).
- `crossmap.py validate`로 매핑의 ISMS-P 코드 정합성을 자동 검사할 수 있습니다.
- 의미검색 모델이 메모리에 떠 있는지는 `rag.py server status`로 보고, 바로 끄려면 `rag.py server stop`을 씁니다.
- 도구를 고쳤다면 `python3 -m unittest discover -s tests`로 회귀 시험을 돌려 주세요(API 키 불필요).

---

## 스킬 · 문서
- **스킬** (`~/.claude/skills/`에 링크로 전역 등록, STEP 1)
  - [skills/legal-answer](skills/legal-answer/SKILL.md) — 표준 답변(근거 인용·계층 태깅·시행일 판정·환각 가드·사고·신고 판단·참고 고지)
  - [skills/kb-table-verify](skills/kb-table-verify/SKILL.md) — 지식베이스의 표를 원본 PDF 이미지와 대조·교정
- **규약**: [CLAUDE.md](CLAUDE.md) — 이 저장소의 출력 규약(MANDATORY)
- **문서**: [docs/00-data-sources.md](docs/00-data-sources.md) 데이터 갭 · [docs/01-architecture.md](docs/01-architecture.md) 아키텍처 · [docs/02-mcp-setup.md](docs/02-mcp-setup.md) MCP · [docs/03-legalize-integration.md](docs/03-legalize-integration.md) 법령·고시 조회 · [docs/04-p2-p3-implementation.md](docs/04-p2-p3-implementation.md) 매핑/개정영향 · [docs/05-rag.md](docs/05-rag.md) RAG · [docs/06-relations.md](docs/06-relations.md) 관계 추출 · [docs/07-third-party-risk.md](docs/07-third-party-risk.md) 제3자 리스크 점검 · [docs/08-compare-table.md](docs/08-compare-table.md) 신구대조표

---

## 사용한 외부 도구 · 데이터

| 항목 | 출처 | 용도 | 라이선스/비고 |
|---|---|---|---|
| **legalize-kr** | [github.com/legalize-kr/legalize-kr](https://github.com/legalize-kr/legalize-kr) | 법령 원문 + Git 개정이력 | MIT(구조) / 법령원문 공공저작물 |
| **admrule-kr** | [github.com/legalize-kr/admrule-kr](https://github.com/legalize-kr/admrule-kr) | 고시·세칙 원문 + Git 개정이력 | MIT(구조) / 행정규칙 원문 공공저작물 |
| **korean-law MCP** | [github.com/chrisryugj/korean-law-mcp](https://github.com/chrisryugj/korean-law-mcp) | 실시간 법령·행정규칙·판례 조회, 인용 검증 | MIT |
| **법제처 Open API** | [open.law.go.kr](https://open.law.go.kr/LSO/openApi/guideList.do) | MCP 백엔드, 고시 부칙·별표(OC 키 필요) | 공공데이터 |
| **ISMS-P 인증기준 안내서** | [개인정보보호위원회](https://www.pipc.go.kr) / KISA | L3 인증기준 RAG | 각 기관 저작물 |
| **개인정보 안전성 확보조치 기준 안내서** | [개인정보보호위원회](https://www.pipc.go.kr) | L2/L3 고시 해설 RAG | 각 기관 저작물 |
| **pypdf** | [pypi.org/project/pypdf](https://pypi.org/project/pypdf/) | PDF 텍스트 추출 | BSD |
| **openpyxl** | [pypi.org/project/openpyxl](https://pypi.org/project/openpyxl/) | 신구대조표 엑셀 출력 | MIT |
| **KURE-v1** | [huggingface.co/nlpai-lab/KURE-v1](https://huggingface.co/nlpai-lab/KURE-v1) | (선택) 한국어 의미검색 모델 | MIT |
| **sentence-transformers / ONNX Runtime** | [sbert.net](https://www.sbert.net) / [onnxruntime.ai](https://onnxruntime.ai) | (선택) 의미검색 모델 실행 | Apache-2.0 / MIT |
| **docling** | [github.com/docling-project/docling](https://github.com/docling-project/docling) | PDF → Markdown(표·레이아웃 인식) | MIT |
| **Claude Code / Agent SDK** | [claude.com/claude-code](https://claude.com/claude-code) | 실행 환경·오케스트레이션 | Anthropic |

> 도구(`tools/`)는 대부분 파이썬 표준 라이브러리만 씁니다(PDF 처리는 pypdf, 엑셀은 openpyxl). 데이터를 받아 두면 오프라인으로도 동작하며, 고시 부칙과 별표를 처음 받을 때만 법제처 API 키와 연결이 필요합니다. 의미검색은 로컬에서 계산하므로 별도 임베딩 API가 필요 없습니다. 단, 검색 결과와 Claude Code가 읽는 문서는 답변 생성을 위해 Anthropic API로 전송되므로, 사내 문서를 넣을 때는 조직의 AI 사용 정책을 확인해 주세요.

---

## 라이선스

이 저장소의 **코드·문서·데이터 구조**는 MIT License로 배포합니다. 전문은 [LICENSE](LICENSE)에 있습니다.

단, **법령 원문·행정규칙·인증기준 안내서 등 원자료는 각 소관기관의 저작물**이며 해당 이용조건을 따릅니다(대한민국 법령은 공공저작물). 이 저장소는 원자료를 참조·조회하며, 안내서 원문은 싣지 않습니다. 근거 확인용 고시·세칙 발췌본(`data/third_party_src/`)과 매핑·기준 목록 같은 정형 데이터(`data/*.json`)는 들어 있습니다.

---

> ⚠️ 본 도구의 답변은 **참고용이며 법률 자문이 아닙니다.** 실제 적용 전 최신 개정본과 소관기관 유권해석을 반드시 확인해 주세요.
