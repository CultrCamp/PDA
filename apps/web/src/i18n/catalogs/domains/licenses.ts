const licensesKo = {
  "licenses.loadError": "라이선스 고지를 표시할 수 없습니다.",
  "licenses.back": "돌아가기",
  "licenses.title": "라이선스 · 출처 고지",
  "licenses.badge": "인증 불필요 · 정적 페이지",
  "licenses.meta": "매니페스트 v{schemaVersion} · 기준일 {updatedAt}",
  "licenses.intro": "프로젝트와 제3자 구성요소의 라이선스 고지입니다.",
  "licenses.searchLabel": "이름 · 라이선스 검색",
  "licenses.searchPlaceholder": "이름 · 라이선스 검색...",
  "licenses.filterGroup": "분류 필터",
  "licenses.filterAll": "전체",
  "licenses.empty": "검색 결과가 없습니다.",
  "licenses.resetSearch": "검색 초기화",
  "licenses.version": "버전",
  "licenses.copyright": "저작권",
  "licenses.source": "출처",
  "licenses.textHide": "라이선스 전문 접기",
  "licenses.textShow": "라이선스 전문 보기",
  "licenses.textCaption": "로컬 라이선스 원문 · 원문 무수정",
  "licenses.excluded": "제외 항목",

  "licenses.category.project": "프로젝트",
  "licenses.category.webRuntime": "웹 런타임 라이브러리",
  "licenses.category.serverRuntime": "서버 런타임 라이브러리",
  "licenses.category.colorScheme": "내장 컬러 스킴",
  "licenses.category.bundledCharacter": "번들 캐릭터 자산",
  "licenses.category.upstream": "업스트림 · 벤더 구성요소",

  "licenses.exclusion.devDependencyReason":
    "개발 전용 의존성 (배포 산출물 미포함)",
  "licenses.exclusion.pythonDevDependencyReason":
    "개발 전용 Python 의존성 (서버 배포 산출물 미포함)",
  "licenses.exclusion.platformWindows":
    "Windows 전용 플랫폼 조건부 의존성 (서버 배포 대상 Linux에서는 설치·포함되지 않음)",
  "licenses.exclusion.platformEmscripten":
    "Emscripten 전용 플랫폼 조건부 의존성 (서버 배포 대상 Linux에서는 설치·포함되지 않음)",
  "licenses.exclusion.vendorModels":
    "업스트림 번들 모델(langcore / 语核酱, CC-BY-NC-ND-4.0)입니다. 복사·참조·서빙·번들링하지 않습니다.",
  "licenses.exclusion.vendorCharacters":
    "업스트림 커뮤니티 캐릭터 자산(CC-BY-NC-ND-4.0 및 ai-* 개별 비상업 라이선스)입니다. 복사·참조·서빙·번들링하지 않습니다.",
  "licenses.exclusion.vendorMediapipe":
    "업스트림 mediapipe 자산(Apache-2.0, Phase 1 미사용)입니다. 복사·참조·서빙·번들링하지 않습니다.",
  "licenses.exclusion.userCharacterPacks.name": "사용자 제공 캐릭터팩",
  "licenses.exclusion.userCharacterPacks.reason":
    "사용자가 등록한 자산은 등록·편집 화면에서 출처와 라이선스를 표시합니다.",
  "licenses.exclusion.customColorSchemes.name": "사용자 정의 컬러 스킴",
  "licenses.exclusion.customColorSchemes.reason":
    "사용자가 등록한 컬러 스킴은 설정 화면에서 출처와 라이선스를 표시합니다.",
  "licenses.exclusion.testAssets.name": "테스트 전용 합성 자산",
  "licenses.exclusion.testAssets.reason":
    "packages/live2d-adapter/fixtures/synthetic/의 프로젝트 자체 합성 테스트 자산입니다. 테스트에서만 사용하며 배포 산출물에 포함되지 않습니다.",

  "licenses.entry.characterHanakaHaru.name": "하나카 하루 (Hanaka Haru)",
  "licenses.entry.characterHanakaHaru.notes":
    "모델 ID: hanaka-haru · 43파츠 · 비상업적 이용 및 저작자 서면 허가 없는 파츠·아트워크 변형 재배포를 금지합니다.",
  "licenses.entry.characterIruka.name": "iRUKA (이루카)",
  "licenses.entry.characterIruka.notes":
    "모델 ID: iruka · 41파츠 · 비상업적 이용 및 저작자 서면 허가 없는 파츠·아트워크 변형 재배포를 금지합니다.",
  "licenses.entry.characterBaekSundeok.name": "백순덕",
  "licenses.entry.characterBaekSundeok.notes":
    "모델 ID: baek-sundeok · 46파츠 · 비상업적 이용 및 저작자 서면 허가 없는 파츠·아트워크 변형 재배포를 금지합니다.",
  "licenses.entry.project.copyright": "PDA 프로젝트 기여자",
  "licenses.entry.project.notes":
    "대응 소스(Corresponding Source)는 배포 시 확정된 경로로 제공됩니다. @pda/live2d-adapter를 포함합니다.",
  "licenses.entry.upstreamLangcore.copyright":
    "저작권 고지 없음 (LICENSE에 저작권 표시 없음)",
  "licenses.entry.upstreamLangcore.notes":
    "git submodule 고정. 원본 무수정 유지. 수정 필요 시 vendor/patches/로 관리합니다.",
  "licenses.entry.upstreamBanana.copyright":
    "저작권 고지 없음 (LICENSE.md에 저작권 표시 없음)",
  "licenses.entry.upstreamBanana.notes":
    "LangCore upstream이 사용하는 WebGL2/물리/rig 파서 코어 SDK (npm exact pin).",
  "licenses.entry.fastmcpSlim.notes":
    "fastmcp과 동일 저장소·버전이며, 배포 휠에 별도 LICENSE 파일이 없어 fastmcp의 라이선스 원문(Apache-2.0)을 사용합니다.",

  "licenses.copyright.noneWithDetail": "저작권 고지 없음 ({detail})",
  "licenses.colorScheme.presetCount": "{count}개 프리셋",
  "licenses.colorScheme.presetCountWithList": "{count}개 프리셋 ({palettes})",
} as const;

export type LicensesMessageKey = keyof typeof licensesKo;

const licensesJa: Record<LicensesMessageKey, string> = {
  "licenses.loadError": "ライセンス表示を表示できません。",
  "licenses.back": "戻る",
  "licenses.title": "ライセンス · 出典表示",
  "licenses.badge": "認証不要 · 静的ページ",
  "licenses.meta": "マニフェスト v{schemaVersion} · 基準日 {updatedAt}",
  "licenses.intro": "プロジェクトと第三者コンポーネントのライセンス表示です。",
  "licenses.searchLabel": "名前 · ライセンス検索",
  "licenses.searchPlaceholder": "名前 · ライセンス検索...",
  "licenses.filterGroup": "分類フィルター",
  "licenses.filterAll": "すべて",
  "licenses.empty": "検索結果がありません。",
  "licenses.resetSearch": "検索をリセット",
  "licenses.version": "バージョン",
  "licenses.copyright": "著作権",
  "licenses.source": "出典",
  "licenses.textHide": "ライセンス全文を閉じる",
  "licenses.textShow": "ライセンス全文を表示",
  "licenses.textCaption": "ローカルライセンス原文 · 原文無修正",
  "licenses.excluded": "除外項目",

  "licenses.category.project": "プロジェクト",
  "licenses.category.webRuntime": "ウェブランタイムライブラリ",
  "licenses.category.serverRuntime": "サーバーランタイムライブラリ",
  "licenses.category.colorScheme": "内蔵カラースキーム",
  "licenses.category.bundledCharacter": "バンドルキャラクターアセット",
  "licenses.category.upstream": "アップストリーム · ベンダーコンポーネント",

  "licenses.exclusion.devDependencyReason":
    "開発専用の依存関係（配布成果物に含まれません）",
  "licenses.exclusion.pythonDevDependencyReason":
    "開発専用の Python 依存関係（サーバー配布成果物に含まれません）",
  "licenses.exclusion.platformWindows":
    "Windows 専用のプラットフォーム条件付き依存関係（サーバー配布対象の Linux ではインストール・同梱されません）",
  "licenses.exclusion.platformEmscripten":
    "Emscripten 専用のプラットフォーム条件付き依存関係（サーバー配布対象の Linux ではインストール・同梱されません）",
  "licenses.exclusion.vendorModels":
    "アップストリームのバンドルモデル（langcore / 语核酱、CC-BY-NC-ND-4.0）です。複製・参照・配信・バンドルしません。",
  "licenses.exclusion.vendorCharacters":
    "アップストリームのコミュニティキャラクターアセット（CC-BY-NC-ND-4.0 および ai-* 個別の非商用ライセンス）です。複製・参照・配信・バンドルしません。",
  "licenses.exclusion.vendorMediapipe":
    "アップストリームの mediapipe アセット（Apache-2.0、Phase 1 未使用）です。複製・参照・配信・バンドルしません。",
  "licenses.exclusion.userCharacterPacks.name": "ユーザー提供キャラクターパック",
  "licenses.exclusion.userCharacterPacks.reason":
    "ユーザーが登録したアセットは登録・編集画面で出典とライセンスを表示します。",
  "licenses.exclusion.customColorSchemes.name": "ユーザー定義カラースキーム",
  "licenses.exclusion.customColorSchemes.reason":
    "ユーザーが登録したカラースキームは設定画面で出典とライセンスを表示します。",
  "licenses.exclusion.testAssets.name": "テスト専用の合成アセット",
  "licenses.exclusion.testAssets.reason":
    "packages/live2d-adapter/fixtures/synthetic/ のプロジェクト独自の合成テストアセットです。テストでのみ使用し、配布成果物には含まれません。",

  "licenses.entry.characterHanakaHaru.name": "ハナカ・ハル (Hanaka Haru)",
  "licenses.entry.characterHanakaHaru.notes":
    "モデル ID: hanaka-haru · 43 パーツ · 非商業利用および作者の書面許可のないパーツ・アートワークの改変再配布を禁止します。",
  "licenses.entry.characterIruka.name": "iRUKA (イルカ)",
  "licenses.entry.characterIruka.notes":
    "モデル ID: iruka · 41 パーツ · 非商業利用および作者の書面許可のないパーツ・アートワークの改変再配布を禁止します。",
  "licenses.entry.characterBaekSundeok.name": "ペク・スンドク",
  "licenses.entry.characterBaekSundeok.notes":
    "モデル ID: baek-sundeok · 46 パーツ · 非商業利用および作者の書面許可のないパーツ・アートワークの改変再配布を禁止します。",
  "licenses.entry.project.copyright": "PDA プロジェクトの貢献者",
  "licenses.entry.project.notes":
    "対応ソース（Corresponding Source）は配布時に確定した経路で提供されます。@pda/live2d-adapter を含みます。",
  "licenses.entry.upstreamLangcore.copyright":
    "著作権表示なし（LICENSE に著作権表示なし）",
  "licenses.entry.upstreamLangcore.notes":
    "git submodule で固定。原本を無修正で維持。修正が必要な場合は vendor/patches/ で管理します。",
  "licenses.entry.upstreamBanana.copyright":
    "著作権表示なし（LICENSE.md に著作権表示なし）",
  "licenses.entry.upstreamBanana.notes":
    "LangCore upstream が使用する WebGL2／物理／rig パーサーコア SDK（npm exact pin）。",
  "licenses.entry.fastmcpSlim.notes":
    "fastmcp と同一リポジトリ・バージョンで、配布ホイールに別途 LICENSE ファイルがないため fastmcp のライセンス原文（Apache-2.0）を使用します。",

  "licenses.copyright.noneWithDetail": "著作権表示なし（{detail}）",
  "licenses.colorScheme.presetCount": "{count} 個のプリセット",
  "licenses.colorScheme.presetCountWithList":
    "{count} 個のプリセット ({palettes})",
};

const licensesZhCN: Record<LicensesMessageKey, string> = {
  "licenses.loadError": "无法显示许可证声明。",
  "licenses.back": "返回",
  "licenses.title": "许可证 · 来源声明",
  "licenses.badge": "无需认证 · 静态页面",
  "licenses.meta": "清单 v{schemaVersion} · 基准日 {updatedAt}",
  "licenses.intro": "项目与第三方组件的许可证声明。",
  "licenses.searchLabel": "名称 · 许可证搜索",
  "licenses.searchPlaceholder": "名称 · 许可证搜索...",
  "licenses.filterGroup": "分类筛选",
  "licenses.filterAll": "全部",
  "licenses.empty": "没有搜索结果。",
  "licenses.resetSearch": "重置搜索",
  "licenses.version": "版本",
  "licenses.copyright": "版权",
  "licenses.source": "来源",
  "licenses.textHide": "收起许可证全文",
  "licenses.textShow": "查看许可证全文",
  "licenses.textCaption": "本地许可证原文 · 原文未修改",
  "licenses.excluded": "排除项",

  "licenses.category.project": "项目",
  "licenses.category.webRuntime": "Web 运行时库",
  "licenses.category.serverRuntime": "服务器运行时库",
  "licenses.category.colorScheme": "内置配色方案",
  "licenses.category.bundledCharacter": "内置角色资源",
  "licenses.category.upstream": "上游 · 供应商组件",

  "licenses.exclusion.devDependencyReason": "开发专用依赖（不包含在发布产物中）",
  "licenses.exclusion.pythonDevDependencyReason":
    "开发专用 Python 依赖（不包含在服务器发布产物中）",
  "licenses.exclusion.platformWindows":
    "Windows 专用平台条件依赖（服务器发布目标 Linux 中不会安装或包含）",
  "licenses.exclusion.platformEmscripten":
    "Emscripten 专用平台条件依赖（服务器发布目标 Linux 中不会安装或包含）",
  "licenses.exclusion.vendorModels":
    "上游内置模型（langcore / 语核酱，CC-BY-NC-ND-4.0）。不复制、不引用、不提供服务、不打包。",
  "licenses.exclusion.vendorCharacters":
    "上游社区角色资源（CC-BY-NC-ND-4.0 及 ai-* 单独非商业许可）。不复制、不引用、不提供服务、不打包。",
  "licenses.exclusion.vendorMediapipe":
    "上游 mediapipe 资源（Apache-2.0，Phase 1 未使用）。不复制、不引用、不提供服务、不打包。",
  "licenses.exclusion.userCharacterPacks.name": "用户提供的角色包",
  "licenses.exclusion.userCharacterPacks.reason":
    "用户注册的资源会在注册与编辑界面显示来源和许可证。",
  "licenses.exclusion.customColorSchemes.name": "用户自定义配色方案",
  "licenses.exclusion.customColorSchemes.reason":
    "用户注册的配色方案会在设置界面显示来源和许可证。",
  "licenses.exclusion.testAssets.name": "仅测试用合成资源",
  "licenses.exclusion.testAssets.reason":
    "packages/live2d-adapter/fixtures/synthetic/ 的项目自有合成测试资源。仅用于测试，不包含在发布产物中。",

  "licenses.entry.characterHanakaHaru.name": "花华春 (Hanaka Haru)",
  "licenses.entry.characterHanakaHaru.notes":
    "模型 ID: hanaka-haru · 43 个部件 · 禁止非商业使用及未经作者书面许可修改或再分发部件与美术资源。",
  "licenses.entry.characterIruka.name": "iRUKA（伊鲁卡）",
  "licenses.entry.characterIruka.notes":
    "模型 ID: iruka · 41 个部件 · 禁止非商业使用及未经作者书面许可修改或再分发部件与美术资源。",
  "licenses.entry.characterBaekSundeok.name": "白顺德",
  "licenses.entry.characterBaekSundeok.notes":
    "模型 ID: baek-sundeok · 46 个部件 · 禁止非商业使用及未经作者书面许可修改或再分发部件与美术资源。",
  "licenses.entry.project.copyright": "PDA 项目贡献者",
  "licenses.entry.project.notes":
    "对应源码（Corresponding Source）将在发布时按确定路径提供。包含 @pda/live2d-adapter。",
  "licenses.entry.upstreamLangcore.copyright": "无版权声明（LICENSE 中无版权标示）",
  "licenses.entry.upstreamLangcore.notes":
    "固定 git submodule。保持原样不修改。如需修改则在 vendor/patches/ 中管理。",
  "licenses.entry.upstreamBanana.copyright":
    "无版权声明（LICENSE.md 中无版权标示）",
  "licenses.entry.upstreamBanana.notes":
    "LangCore upstream 使用的 WebGL2/物理/rig 解析核心 SDK（npm exact pin）。",
  "licenses.entry.fastmcpSlim.notes":
    "与 fastmcp 同仓库同版本，因发布 wheel 中没有单独的 LICENSE 文件，使用 fastmcp 的许可证原文（Apache-2.0）。",

  "licenses.copyright.noneWithDetail": "无版权声明（{detail}）",
  "licenses.colorScheme.presetCount": "{count} 个预设",
  "licenses.colorScheme.presetCountWithList": "{count} 个预设 ({palettes})",
};

const licensesZhTW: Record<LicensesMessageKey, string> = {
  "licenses.loadError": "無法顯示授權聲明。",
  "licenses.back": "返回",
  "licenses.title": "授權 · 來源聲明",
  "licenses.badge": "無需驗證 · 靜態頁面",
  "licenses.meta": "清單 v{schemaVersion} · 基準日 {updatedAt}",
  "licenses.intro": "專案與第三方元件的授權聲明。",
  "licenses.searchLabel": "名稱 · 授權搜尋",
  "licenses.searchPlaceholder": "名稱 · 授權搜尋...",
  "licenses.filterGroup": "分類篩選",
  "licenses.filterAll": "全部",
  "licenses.empty": "沒有搜尋結果。",
  "licenses.resetSearch": "重設搜尋",
  "licenses.version": "版本",
  "licenses.copyright": "著作權",
  "licenses.source": "來源",
  "licenses.textHide": "收合授權全文",
  "licenses.textShow": "檢視授權全文",
  "licenses.textCaption": "本機授權原文 · 原文未修改",
  "licenses.excluded": "排除項目",

  "licenses.category.project": "專案",
  "licenses.category.webRuntime": "Web 執行階段程式庫",
  "licenses.category.serverRuntime": "伺服器執行階段程式庫",
  "licenses.category.colorScheme": "內建配色配置",
  "licenses.category.bundledCharacter": "內建角色資源",
  "licenses.category.upstream": "上游 · 供應商元件",

  "licenses.exclusion.devDependencyReason": "開發專用相依套件（不包含在發佈產物中）",
  "licenses.exclusion.pythonDevDependencyReason":
    "開發專用 Python 相依套件（不包含在伺服器發佈產物中）",
  "licenses.exclusion.platformWindows":
    "Windows 專用平台條件相依套件（伺服器發佈目標 Linux 中不會安裝或包含）",
  "licenses.exclusion.platformEmscripten":
    "Emscripten 專用平台條件相依套件（伺服器發佈目標 Linux 中不會安裝或包含）",
  "licenses.exclusion.vendorModels":
    "上游內建模型（langcore / 语核酱，CC-BY-NC-ND-4.0）。不複製、不參照、不提供服務、不封裝。",
  "licenses.exclusion.vendorCharacters":
    "上游社群角色資源（CC-BY-NC-ND-4.0 及 ai-* 個別非商業授權）。不複製、不參照、不提供服務、不封裝。",
  "licenses.exclusion.vendorMediapipe":
    "上游 mediapipe 資源（Apache-2.0，Phase 1 未使用）。不複製、不參照、不提供服務、不封裝。",
  "licenses.exclusion.userCharacterPacks.name": "使用者提供的角色包",
  "licenses.exclusion.userCharacterPacks.reason":
    "使用者註冊的資源會在註冊與編輯畫面顯示來源與授權。",
  "licenses.exclusion.customColorSchemes.name": "使用者自訂配色配置",
  "licenses.exclusion.customColorSchemes.reason":
    "使用者註冊的配色配置會在設定畫面顯示來源與授權。",
  "licenses.exclusion.testAssets.name": "僅測試用合成資源",
  "licenses.exclusion.testAssets.reason":
    "packages/live2d-adapter/fixtures/synthetic/ 的專案自有合成測試資源。僅用於測試，不包含在發佈產物中。",

  "licenses.entry.characterHanakaHaru.name": "花華春 (Hanaka Haru)",
  "licenses.entry.characterHanakaHaru.notes":
    "模型 ID: hanaka-haru · 43 個部件 · 禁止非商業使用及未經作者書面許可修改或再散布部件與美術資源。",
  "licenses.entry.characterIruka.name": "iRUKA（伊露卡）",
  "licenses.entry.characterIruka.notes":
    "模型 ID: iruka · 41 個部件 · 禁止非商業使用及未經作者書面許可修改或再散布部件與美術資源。",
  "licenses.entry.characterBaekSundeok.name": "白順德",
  "licenses.entry.characterBaekSundeok.notes":
    "模型 ID: baek-sundeok · 46 個部件 · 禁止非商業使用及未經作者書面許可修改或再散布部件與美術資源。",
  "licenses.entry.project.copyright": "PDA 專案貢獻者",
  "licenses.entry.project.notes":
    "對應原始碼（Corresponding Source）將於發佈時依確定路徑提供。包含 @pda/live2d-adapter。",
  "licenses.entry.upstreamLangcore.copyright": "無著作權聲明（LICENSE 中無著作權標示）",
  "licenses.entry.upstreamLangcore.notes":
    "固定 git submodule。保持原樣不修改。如需修改則在 vendor/patches/ 中管理。",
  "licenses.entry.upstreamBanana.copyright":
    "無著作權聲明（LICENSE.md 中無著作權標示）",
  "licenses.entry.upstreamBanana.notes":
    "LangCore upstream 使用的 WebGL2／物理／rig 解析核心 SDK（npm exact pin）。",
  "licenses.entry.fastmcpSlim.notes":
    "與 fastmcp 同倉庫同版本，因發佈 wheel 中沒有獨立的 LICENSE 檔案，使用 fastmcp 的授權原文（Apache-2.0）。",

  "licenses.copyright.noneWithDetail": "無著作權聲明（{detail}）",
  "licenses.colorScheme.presetCount": "{count} 個預設",
  "licenses.colorScheme.presetCountWithList": "{count} 個預設 ({palettes})",
};

const licensesEn: Record<LicensesMessageKey, string> = {
  "licenses.loadError": "Unable to display license notices.",
  "licenses.back": "Back",
  "licenses.title": "Licenses · Source notices",
  "licenses.badge": "No sign-in required · Static page",
  "licenses.meta": "Manifest v{schemaVersion} · Reference date {updatedAt}",
  "licenses.intro": "License notices for the project and third-party components.",
  "licenses.searchLabel": "Search name · license",
  "licenses.searchPlaceholder": "Search name · license...",
  "licenses.filterGroup": "Category filter",
  "licenses.filterAll": "All",
  "licenses.empty": "No search results.",
  "licenses.resetSearch": "Reset search",
  "licenses.version": "Version",
  "licenses.copyright": "Copyright",
  "licenses.source": "Source",
  "licenses.textHide": "Hide license text",
  "licenses.textShow": "Show license text",
  "licenses.textCaption": "Local license text · Unmodified",
  "licenses.excluded": "Excluded items",

  "licenses.category.project": "Project",
  "licenses.category.webRuntime": "Web runtime libraries",
  "licenses.category.serverRuntime": "Server runtime libraries",
  "licenses.category.colorScheme": "Built-in color schemes",
  "licenses.category.bundledCharacter": "Bundled character assets",
  "licenses.category.upstream": "Upstream · Vendor components",

  "licenses.exclusion.devDependencyReason":
    "Development-only dependency (not included in release artifacts)",
  "licenses.exclusion.pythonDevDependencyReason":
    "Development-only Python dependency (not included in server release artifacts)",
  "licenses.exclusion.platformWindows":
    "Windows-only platform conditional dependency (not installed or included on the Linux server target)",
  "licenses.exclusion.platformEmscripten":
    "Emscripten-only platform conditional dependency (not installed or included on the Linux server target)",
  "licenses.exclusion.vendorModels":
    "Upstream bundled model (langcore / 语核酱, CC-BY-NC-ND-4.0). Not copied, referenced, served, or bundled.",
  "licenses.exclusion.vendorCharacters":
    "Upstream community character assets (CC-BY-NC-ND-4.0 and per-asset ai-* non-commercial licenses). Not copied, referenced, served, or bundled.",
  "licenses.exclusion.vendorMediapipe":
    "Upstream mediapipe assets (Apache-2.0, unused in Phase 1). Not copied, referenced, served, or bundled.",
  "licenses.exclusion.userCharacterPacks.name": "User-provided character packs",
  "licenses.exclusion.userCharacterPacks.reason":
    "User-registered assets show their source and license in the registration and edit screens.",
  "licenses.exclusion.customColorSchemes.name": "User-defined color schemes",
  "licenses.exclusion.customColorSchemes.reason":
    "User-registered color schemes show their source and license in the settings screen.",
  "licenses.exclusion.testAssets.name": "Test-only synthetic assets",
  "licenses.exclusion.testAssets.reason":
    "Project-owned synthetic test assets under packages/live2d-adapter/fixtures/synthetic/. Used only in tests and not included in release artifacts.",

  "licenses.entry.characterHanakaHaru.name": "Hanaka Haru",
  "licenses.entry.characterHanakaHaru.notes":
    "Model ID: hanaka-haru · 43 parts · Non-commercial use only; redistribution of modified parts or artwork without the author's written permission is prohibited.",
  "licenses.entry.characterIruka.name": "iRUKA (Iruka)",
  "licenses.entry.characterIruka.notes":
    "Model ID: iruka · 41 parts · Non-commercial use only; redistribution of modified parts or artwork without the author's written permission is prohibited.",
  "licenses.entry.characterBaekSundeok.name": "Baek Sundeok",
  "licenses.entry.characterBaekSundeok.notes":
    "Model ID: baek-sundeok · 46 parts · Non-commercial use only; redistribution of modified parts or artwork without the author's written permission is prohibited.",
  "licenses.entry.project.copyright": "PDA project contributors",
  "licenses.entry.project.notes":
    "Corresponding Source is provided at the path finalized for distribution. Includes @pda/live2d-adapter.",
  "licenses.entry.upstreamLangcore.copyright":
    "No copyright notice (no copyright marking in LICENSE)",
  "licenses.entry.upstreamLangcore.notes":
    "Pinned git submodule. Kept unmodified. If changes are needed, manage them under vendor/patches/.",
  "licenses.entry.upstreamBanana.copyright":
    "No copyright notice (no copyright marking in LICENSE.md)",
  "licenses.entry.upstreamBanana.notes":
    "WebGL2/physics/rig parser core SDK used by LangCore upstream (npm exact pin).",
  "licenses.entry.fastmcpSlim.notes":
    "Same repository and version as fastmcp; since the distribution wheel has no separate LICENSE file, the fastmcp license text (Apache-2.0) is used.",

  "licenses.copyright.noneWithDetail": "No copyright notice ({detail})",
  "licenses.colorScheme.presetCount": "{count} presets",
  "licenses.colorScheme.presetCountWithList": "{count} presets ({palettes})",
};

export const licensesCatalogs = {
  ko: licensesKo,
  ja: licensesJa,
  "zh-CN": licensesZhCN,
  "zh-TW": licensesZhTW,
  en: licensesEn,
} as const;
