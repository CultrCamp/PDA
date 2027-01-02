const integrationsKo = {
  "integrations.kind.mcpHttp": "MCP · Streamable HTTP",
  "integrations.kind.mcpStdio": "MCP · STDIO",
  "integrations.kind.native": "Native adapter",

  "integrations.authType.none": "인증 없음",
  "integrations.authType.bearer": "Bearer 토큰",
  "integrations.authType.header": "사용자 Header",
  "integrations.authType.query": "쿼리 파라미터",
  "integrations.authType.oauth2": "OAuth2",

  "integrations.oauthFlow.clientCredentials": "Client Credentials",
  "integrations.oauthFlow.authorizationCode": "Authorization Code (PKCE)",

  "integrations.effect.serverRead": "서버 읽기",
  "integrations.effect.knowledgeRead": "지식 읽기",
  "integrations.effect.webSearch": "웹 검색",
  "integrations.effect.weatherRead": "날씨 읽기",
  "integrations.effect.serverWrite": "서버 쓰기",
  "integrations.effect.emailRead": "이메일 읽기",
  "integrations.effect.emailWrite": "이메일 쓰기",
  "integrations.effect.emailDelete": "이메일 삭제",
  "integrations.effect.emailMove": "이메일 이동",
  "integrations.effect.payment": "결제",
  "integrations.effect.shell": "셸",
  "integrations.effect.dockerSocket": "Docker 소켓",
  "integrations.effect.calendarRead": "일정 읽기",
  "integrations.effect.calendarWrite": "일정 쓰기",
  "integrations.effect.taskRead": "할 일 읽기",
  "integrations.effect.taskWrite": "할 일 쓰기",
  "integrations.effect.taskDelete": "할 일 삭제",
  "integrations.effect.reminderWrite": "리마인더 쓰기",
  "integrations.effect.documentRead": "문서 읽기",
  "integrations.effect.documentWrite": "문서 쓰기",
  "integrations.effect.smartHomeRead": "스마트홈 읽기",
  "integrations.effect.smartHomeWrite": "스마트홈 쓰기",
  "integrations.effect.messageSend": "메시지 발송",
  "integrations.effect.userMcp": "사용자 MCP",

  "integrations.errorCode.integrationMissing": "요청한 MCP 통합을 찾을 수 없습니다.",
  "integrations.errorCode.integrationLabelConflict": "같은 이름의 MCP 통합이 이미 있습니다.",
  "integrations.errorCode.commandNotAllowed":
    "STDIO 실행 명령을 사용할 수 없습니다. 서버 설정을 확인해 주세요.",
  "integrations.errorCode.cwdNotAllowed":
    "STDIO 작업 디렉터리를 사용할 수 없습니다. 서버 설정을 확인해 주세요.",
  "integrations.errorCode.endpointNotAllowed":
    "MCP 서버 주소를 사용할 수 없습니다. HTTPS 주소인지 확인해 주세요.",
  "integrations.errorCode.authNotAllowed": "MCP HTTP 통합에만 인증을 설정할 수 있습니다.",
  "integrations.errorCode.secretRequired": "인증 방식에 필요한 비밀값을 입력해 주세요.",
  "integrations.errorCode.authHeaderRequired": "인증 헤더 이름을 확인해 주세요.",
  "integrations.errorCode.authQueryParamRequired":
    "인증 쿼리 파라미터 이름을 확인해 주세요.",
  "integrations.errorCode.oauth2TokenUrlRequired": "토큰 URL을 입력해 주세요.",
  "integrations.errorCode.oauth2TokenUrlInvalid": "토큰 URL은 HTTPS여야 합니다.",
  "integrations.errorCode.oauth2AuthorizationUrlRequired": "인증 URL을 입력해 주세요.",
  "integrations.errorCode.oauth2AuthorizationUrlInvalid": "인증 URL은 HTTPS여야 합니다.",
  "integrations.errorCode.oauth2ClientIdRequired": "클라이언트 ID를 입력해 주세요.",
  "integrations.errorCode.oauthDiscoveryFailed":
    "MCP 서버의 OAuth 설정을 자동으로 찾지 못했습니다.",
  "integrations.errorCode.oauthRegistrationFailed":
    "OAuth 클라이언트를 자동으로 등록하지 못했습니다.",
  "integrations.errorCode.oauthNotConfigured": "인증 설정이 완료되지 않았습니다.",
  "integrations.errorCode.oauthStateInvalid":
    "인증 상태가 유효하지 않거나 만료되었습니다.",
  "integrations.errorCode.oauthExchangeFailed": "토큰 교환에 실패했습니다.",
  "integrations.errorCode.oauthNotAuthorized":
    "인증이 필요합니다. 연동 화면에서 인증을 시작해 주세요.",
  "integrations.errorCode.oauthTokenRefreshFailed":
    "토큰을 갱신하지 못했습니다. 다시 인증해 주세요.",
  "integrations.errorCode.integrationDisabled": "비활성화된 MCP 통합입니다.",
  "integrations.errorCode.secretMissing":
    "MCP 인증 비밀이 저장되지 않았습니다. 비밀값을 다시 입력해 주세요.",
  "integrations.errorCode.discoveryFailed":
    "MCP 서버에서 도구 목록을 가져오지 못했습니다.",
  "integrations.errorCode.templateInvalid": "위젯 템플릿 형식이 올바르지 않습니다.",
  "integrations.errorCode.templateTooLarge": "위젯 템플릿이 허용 크기를 초과했습니다.",
  "integrations.errorCode.templateRequired": "위젯 템플릿이 필요합니다.",
  "integrations.errorCode.guidelineRequired": "위젯 가이드라인이 필요합니다.",
  "integrations.errorCode.guidelineTooLarge":
    "위젯 가이드라인이 허용 크기를 초과했습니다.",
  "integrations.errorCode.paramsSchemaInvalid":
    "위젯 파라미터 스키마가 올바르지 않습니다.",
  "integrations.errorCode.paramsSchemaTooLarge":
    "위젯 파라미터 스키마가 허용 크기를 초과했습니다.",
  "integrations.errorCode.integrationStorageUnavailable":
    "MCP 통합 저장소에 연결할 수 없습니다.",
  "integrations.errorCode.invalidRequest": "입력값을 확인해 주세요.",
  "integrations.errorCode.mailMcpExecutableUnavailable":
    "메일 MCP 실행 파일을 사용할 수 없습니다. 서버 설치 상태를 확인해 주세요.",
  "integrations.errorCode.mailMcpConfigUnavailable":
    "메일 MCP 설정 파일을 사용할 수 없습니다. 서버 설치 상태를 확인해 주세요.",
  "integrations.errorCode.mailMcpManagedFieldsImmutable":
    "메일 MCP 통합의 실행 설정은 서버가 관리하므로 변경할 수 없습니다.",
  "integrations.errorCode.notMailMcpIntegration":
    "메일 MCP 통합만 수정할 수 있습니다.",

  "integrations.mailMcp.label": "메일 MCP",
  "integrations.mailMcp.add": "메일 MCP 추가",
  "integrations.mailMcp.loading": "메일 MCP 통합을 불러오는 중입니다.",

  "integrations.error.requestFailed": "MCP 통합 요청을 처리할 수 없습니다.",

  "integrations.bundled.clock": "시계",
  "integrations.bundled.calendar": "달력",
  "integrations.bundled.schedule": "일정",

  "integrations.tools.none": "도구 없음",
  "integrations.tools.summary": "{count}개 도구 · {effects}",

  "integrations.transport.endpointUnset": "(서버 주소 미설정)",
  "integrations.transport.commandUnset": "(실행 명령 미설정)",
  "integrations.transport.nativeAdapter": "서버 내장 어댑터",

  "integrations.settings.loadFallback": "MCP 통합 목록을 불러올 수 없습니다.",
  "integrations.settings.oauthSuccess":
    "인증을 완료했습니다. 도구 목록을 새로 불러옵니다.",
  "integrations.settings.oauthFailed": "인증을 완료하지 못했습니다.",
  "integrations.settings.createNotice":
    "{label} MCP를 등록했습니다. 지금 바로 사용할 수 있습니다.",
  "integrations.settings.createFallback": "MCP 통합 등록에 실패했습니다.",
  "integrations.settings.savedUnverified":
    "{message} 통합은 저장되었지만 설정을 확인하지 못했습니다. 설정을 확인한 뒤 다시 활성화해 주세요.",
  "integrations.settings.enabledNotice":
    "{label} MCP를 활성화했습니다. 지금 바로 사용할 수 있습니다.",
  "integrations.settings.disabledNotice":
    "{label} MCP를 비활성화했습니다. 도구와 위젯은 호출되지 않습니다.",
  "integrations.settings.savedNotice": "{label} MCP 설정을 저장했습니다.",
  "integrations.settings.saveFallback": "MCP 설정 저장에 실패했습니다.",
  "integrations.settings.deleteNotice": "{label} MCP를 삭제했습니다.",
  "integrations.settings.deleteFallback": "MCP 삭제에 실패했습니다.",
  "integrations.settings.manifestRefreshNotice":
    "{label} MCP의 매니페스트를 다시 읽었습니다.",
  "integrations.settings.manifestRefreshFallback": "MCP 매니페스트를 다시 읽지 못했습니다.",
  "integrations.settings.authRequired": "인증이 필요합니다. {message}",
  "integrations.settings.retry": "다시 시도",
  "integrations.settings.offline":
    "오프라인 상태입니다. 마지막으로 불러온 목록을 표시합니다.",
  "integrations.settings.listAria": "등록된 MCP 통합 목록",
  "integrations.settings.listTitle": "등록된 MCP 통합",
  "integrations.settings.addAria": "새 MCP 등록",
  "integrations.settings.loading": "MCP 통합 목록을 불러오는 중입니다.",
  "integrations.settings.empty":
    "등록된 MCP 통합이 없습니다. + 버튼으로 데이터소스 MCP를 등록해 주세요.",

  "integrations.card.manifestRefreshAria": "{label} 매니페스트 다시 읽기",
  "integrations.card.manifestRefreshTitle": "매니페스트 다시 읽기",
  "integrations.card.badgeBundled": "번들",
  "integrations.card.badgeUser": "사용자",
  "integrations.card.badgeActive": "활성",
  "integrations.card.badgeDisabled": "비활성",
  "integrations.card.widgetsCount": "위젯 {count}",
  "integrations.card.widgetsNone": "위젯 없음",
  "integrations.card.promptsCount": "프롬프트 {count}",
  "integrations.card.promptsNone": "프롬프트 없음",
  "integrations.card.resourcesCount": "리소스 {count}",
  "integrations.card.resourcesNone": "리소스 없음",
  "integrations.card.transport": "전송: {summary}",
  "integrations.card.args": "인수: {args}",
  "integrations.card.cwd": "작업 디렉터리: {cwd}",
  "integrations.card.cwdDefault": "서버 기본",
  "integrations.card.auth": "인증: {summary}",
  "integrations.card.tokenUrl": "토큰 URL: {url}",
  "integrations.card.authorizationUrl": "인증 URL: {url}",
  "integrations.card.secretStored": "비밀값: 저장됨",
  "integrations.card.secretUnset": "비밀값: 미설정",
  "integrations.card.permissions": "권한: {summary}",
  "integrations.card.bundledNote":
    "번들 MCP는 기본 제공됩니다. 활성 상태만 전환할 수 있습니다.",
  "integrations.card.oauthStartFallback": "인증을 시작할 수 없습니다.",
  "integrations.card.enabledLabel": "활성",
  "integrations.card.oauthStarting": "인증 시작 중",
  "integrations.card.oauthStart": "인증 시작",
  "integrations.card.toolsHide": "도구 숨기기",
  "integrations.card.toolsShow": "도구 보기",
  "integrations.card.widgetsHide": "위젯 숨기기",
  "integrations.card.widgetsShow": "위젯 보기",
  "integrations.card.promptsHide": "프롬프트 숨기기",
  "integrations.card.promptsShow": "프롬프트 보기",
  "integrations.card.resourcesHide": "리소스 숨기기",
  "integrations.card.resourcesShow": "리소스 보기",
  "integrations.card.editClose": "편집 닫기",
  "integrations.card.editOpen": "편집",
  "integrations.card.delete": "삭제",
  "integrations.card.toolsPanelLabel": "{label} 도구 목록",
  "integrations.card.toolsTitle": "사용 가능한 도구",
  "integrations.card.toolsLoading": "도구 목록을 불러오는 중입니다.",
  "integrations.card.toolsLoadError": "도구 목록을 불러올 수 없습니다.",
  "integrations.card.toolsEmptyEnabled":
    "사용 가능한 도구가 없습니다. 서버 연결과 설정을 확인해 주세요.",
  "integrations.card.toolsEmptyDisabled":
    "사용 가능한 도구가 없습니다. 활성화하면 도구를 사용할 수 있습니다.",
  "integrations.card.widgetsPanelLabel": "{label} 위젯 목록",
  "integrations.card.widgetsTitle": "사용 가능한 위젯",
  "integrations.card.widgetsLoading": "위젯 목록을 불러오는 중입니다.",
  "integrations.card.widgetsLoadError": "위젯 목록을 불러올 수 없습니다.",
  "integrations.card.widgetsDisabled":
    "비활성 상태입니다. 활성화하면 위젯을 사용할 수 있습니다.",
  "integrations.card.widgetsEmpty": "사용 가능한 위젯이 없습니다.",
  "integrations.card.promptsPanelLabel": "{label} 프롬프트 목록",
  "integrations.card.promptsTitle": "사용 가능한 프롬프트",
  "integrations.card.promptsLoading": "프롬프트 목록을 불러오는 중입니다.",
  "integrations.card.promptsLoadError": "프롬프트 목록을 불러올 수 없습니다.",
  "integrations.card.promptsDisabled":
    "비활성 상태입니다. 활성화하면 프롬프트를 사용할 수 있습니다.",
  "integrations.card.promptsEmpty": "사용 가능한 프롬프트가 없습니다.",
  "integrations.card.resourcesPanelLabel": "{label} 리소스 목록",
  "integrations.card.resourcesTitle": "사용 가능한 리소스",
  "integrations.card.resourcesLoading": "리소스 목록을 불러오는 중입니다.",
  "integrations.card.resourcesLoadError": "리소스 목록을 불러올 수 없습니다.",
  "integrations.card.resourcesDisabled":
    "비활성 상태입니다. 활성화하면 리소스를 사용할 수 있습니다.",
  "integrations.card.resourcesEmpty": "사용 가능한 리소스가 없습니다.",
  "integrations.card.resourceTemplates": "리소스 템플릿",

  "integrations.widget.modeTemplate": "템플릿",
  "integrations.widget.modeGuideline": "가이드라인",
  "integrations.widget.originAuto": "자동 생성",
  "integrations.widget.originMcp": "MCP 제공",

  "integrations.prompt.arguments": "인수: {arguments}",

  "integrations.create.title": "새 MCP 등록",
  "integrations.create.closeAria": "새 MCP 등록 닫기",
  "integrations.create.close": "닫기",
  "integrations.create.label": "이름",
  "integrations.create.kind": "종류",
  "integrations.create.endpoint": "서버 주소",
  "integrations.create.secretLabel": "비밀값 (토큰·비밀번호)",
  "integrations.create.secretPlaceholder":
    "서버 암호화 저장 (저장 후 표시되지 않음)",
  "integrations.create.command": "실행 명령",
  "integrations.create.args": "인수 (한 줄에 하나)",
  "integrations.create.cwd": "작업 디렉터리",
  "integrations.create.cwdPlaceholder": "/srv/mcp (허용된 경로)",
  "integrations.create.enabled": "활성",
  "integrations.create.note":
    "등록 후 바로 사용할 수 있습니다. 위젯 지원은 자동으로 판단됩니다.",
  "integrations.create.submit": "MCP 등록",
  "integrations.create.submitting": "저장 중",

  "integrations.edit.secretLabel": "새 비밀값 (비워두면 기존 유지)",
  "integrations.edit.secretPlaceholder": "키 회전 시에만 입력",
  "integrations.edit.cwd": "작업 디렉터리 (비워두면 기존 유지)",
  "integrations.edit.save": "변경 저장",

  "integrations.auth.summary": "MCP HTTP 인증",
  "integrations.auth.method": "인증 방식",
  "integrations.auth.headerName": "Header 이름",
  "integrations.auth.queryParamName": "쿼리 파라미터 이름",
  "integrations.auth.flow": "인증 흐름",
  "integrations.auth.authorizationUrl": "인증 URL",
  "integrations.auth.tokenUrl": "토큰 URL",
  "integrations.auth.clientId": "클라이언트 ID",
  "integrations.auth.scope": "권한 범위 (선택)",
  "integrations.auth.clearStoredSecret": "저장된 비밀값 삭제",
  "integrations.auth.note":
    "비밀값은 서버에 암호화 저장되며 저장 후 다시 표시하지 않습니다.",
  "integrations.auth.noteOAuth2":
    "OAuth2 항목을 비워두면 서버가 자동으로 설정합니다. 비밀값은 서버에 암호화 저장되며 저장 후 다시 표시하지 않습니다.",
} as const;

export type IntegrationsMessageKey = keyof typeof integrationsKo;

const integrationsJa: Record<IntegrationsMessageKey, string> = {
  "integrations.kind.mcpHttp": "MCP · Streamable HTTP",
  "integrations.kind.mcpStdio": "MCP · STDIO",
  "integrations.kind.native": "ネイティブアダプター",

  "integrations.authType.none": "認証なし",
  "integrations.authType.bearer": "Bearer トークン",
  "integrations.authType.header": "カスタムヘッダー",
  "integrations.authType.query": "クエリパラメータ",
  "integrations.authType.oauth2": "OAuth2",

  "integrations.oauthFlow.clientCredentials": "クライアント資格情報",
  "integrations.oauthFlow.authorizationCode": "認可コード (PKCE)",

  "integrations.effect.serverRead": "サーバー読み取り",
  "integrations.effect.knowledgeRead": "ナレッジ読み取り",
  "integrations.effect.webSearch": "ウェブ検索",
  "integrations.effect.weatherRead": "天気読み取り",
  "integrations.effect.serverWrite": "サーバー書き込み",
  "integrations.effect.emailRead": "メール読み取り",
  "integrations.effect.emailWrite": "メール書き込み",
  "integrations.effect.emailDelete": "メール削除",
  "integrations.effect.emailMove": "メール移動",
  "integrations.effect.payment": "決済",
  "integrations.effect.shell": "シェル",
  "integrations.effect.dockerSocket": "Docker ソケット",
  "integrations.effect.calendarRead": "予定読み取り",
  "integrations.effect.calendarWrite": "予定書き込み",
  "integrations.effect.taskRead": "タスク読み取り",
  "integrations.effect.taskWrite": "タスク書き込み",
  "integrations.effect.taskDelete": "タスク削除",
  "integrations.effect.reminderWrite": "リマインダー書き込み",
  "integrations.effect.documentRead": "ドキュメント読み取り",
  "integrations.effect.documentWrite": "ドキュメント書き込み",
  "integrations.effect.smartHomeRead": "スマートホーム読み取り",
  "integrations.effect.smartHomeWrite": "スマートホーム書き込み",
  "integrations.effect.messageSend": "メッセージ送信",
  "integrations.effect.userMcp": "ユーザー MCP",

  "integrations.errorCode.integrationMissing":
    "要求された MCP 統合が見つかりません。",
  "integrations.errorCode.integrationLabelConflict":
    "同じ名前の MCP 統合がすでにあります。",
  "integrations.errorCode.commandNotAllowed":
    "STDIO の実行コマンドを使用できません。サーバー設定を確認してください。",
  "integrations.errorCode.cwdNotAllowed":
    "STDIO の作業ディレクトリを使用できません。サーバー設定を確認してください。",
  "integrations.errorCode.endpointNotAllowed":
    "MCP サーバーアドレスを使用できません。HTTPS アドレスか確認してください。",
  "integrations.errorCode.authNotAllowed":
    "認証を設定できるのは MCP HTTP 統合のみです。",
  "integrations.errorCode.secretRequired":
    "認証方式に必要なシークレットを入力してください。",
  "integrations.errorCode.authHeaderRequired": "認証ヘッダー名を確認してください。",
  "integrations.errorCode.authQueryParamRequired":
    "認証クエリパラメータ名を確認してください。",
  "integrations.errorCode.oauth2TokenUrlRequired":
    "トークン URL を入力してください。",
  "integrations.errorCode.oauth2TokenUrlInvalid":
    "トークン URL は HTTPS である必要があります。",
  "integrations.errorCode.oauth2AuthorizationUrlRequired":
    "認可 URL を入力してください。",
  "integrations.errorCode.oauth2AuthorizationUrlInvalid":
    "認可 URL は HTTPS である必要があります。",
  "integrations.errorCode.oauth2ClientIdRequired":
    "クライアント ID を入力してください。",
  "integrations.errorCode.oauthDiscoveryFailed":
    "MCP サーバーの OAuth 設定を自動で見つけられませんでした。",
  "integrations.errorCode.oauthRegistrationFailed":
    "OAuth クライアントを自動で登録できませんでした。",
  "integrations.errorCode.oauthNotConfigured": "認証設定が完了していません。",
  "integrations.errorCode.oauthStateInvalid":
    "認証状態が無効か期限切れです。",
  "integrations.errorCode.oauthExchangeFailed": "トークン交換に失敗しました。",
  "integrations.errorCode.oauthNotAuthorized":
    "認証が必要です。連携画面から認証を開始してください。",
  "integrations.errorCode.oauthTokenRefreshFailed":
    "トークンを更新できませんでした。再度認証してください。",
  "integrations.errorCode.integrationDisabled": "無効な MCP 統合です。",
  "integrations.errorCode.secretMissing":
    "MCP 認証シークレットが保存されていません。シークレットを再入力してください。",
  "integrations.errorCode.discoveryFailed":
    "MCP サーバーからツール一覧を取得できませんでした。",
  "integrations.errorCode.templateInvalid":
    "ウィジェットテンプレートの形式が正しくありません。",
  "integrations.errorCode.templateTooLarge":
    "ウィジェットテンプレートが許容サイズを超えました。",
  "integrations.errorCode.templateRequired":
    "ウィジェットテンプレートが必要です。",
  "integrations.errorCode.guidelineRequired":
    "ウィジェットガイドラインが必要です。",
  "integrations.errorCode.guidelineTooLarge":
    "ウィジェットガイドラインが許容サイズを超えました。",
  "integrations.errorCode.paramsSchemaInvalid":
    "ウィジェットパラメータスキーマが正しくありません。",
  "integrations.errorCode.paramsSchemaTooLarge":
    "ウィジェットパラメータスキーマが許容サイズを超えました。",
  "integrations.errorCode.integrationStorageUnavailable":
    "MCP 統合ストレージに接続できません。",
  "integrations.errorCode.invalidRequest": "入力値を確認してください。",
  "integrations.errorCode.mailMcpExecutableUnavailable":
    "メール MCP の実行ファイルを使用できません。サーバーのインストール状態を確認してください。",
  "integrations.errorCode.mailMcpConfigUnavailable":
    "メール MCP の設定ファイルを使用できません。サーバーのインストール状態を確認してください。",
  "integrations.errorCode.mailMcpManagedFieldsImmutable":
    "メール MCP 統合の実行設定はサーバーが管理するため変更できません。",
  "integrations.errorCode.notMailMcpIntegration":
    "メール MCP 統合のみ編集できます。",

  "integrations.mailMcp.label": "メール MCP",
  "integrations.mailMcp.add": "メール MCP を追加",
  "integrations.mailMcp.loading": "メール MCP 統合を読み込んでいます。",

  "integrations.error.requestFailed":
    "MCP 統合リクエストを処理できません。",

  "integrations.bundled.clock": "時計",
  "integrations.bundled.calendar": "カレンダー",
  "integrations.bundled.schedule": "スケジュール",

  "integrations.tools.none": "ツールなし",
  "integrations.tools.summary": "{count}個のツール · {effects}",

  "integrations.transport.endpointUnset": "(サーバーアドレス未設定)",
  "integrations.transport.commandUnset": "(実行コマンド未設定)",
  "integrations.transport.nativeAdapter": "サーバー内蔵アダプター",

  "integrations.settings.loadFallback":
    "MCP 統合一覧を読み込めません。",
  "integrations.settings.oauthSuccess":
    "認証を完了しました。ツール一覧を再読み込みします。",
  "integrations.settings.oauthFailed": "認証を完了できませんでした。",
  "integrations.settings.createNotice":
    "{label} MCP を登録しました。すぐに使用できます。",
  "integrations.settings.createFallback":
    "MCP 統合の登録に失敗しました。",
  "integrations.settings.savedUnverified":
    "{message} 統合は保存されましたが、設定を確認できませんでした。設定を確認してから再度有効にしてください。",
  "integrations.settings.enabledNotice":
    "{label} MCP を有効にしました。すぐに使用できます。",
  "integrations.settings.disabledNotice":
    "{label} MCP を無効にしました。ツールとウィジェットは呼び出されません。",
  "integrations.settings.savedNotice":
    "{label} MCP の設定を保存しました。",
  "integrations.settings.saveFallback": "MCP 設定の保存に失敗しました。",
  "integrations.settings.deleteNotice": "{label} MCP を削除しました。",
  "integrations.settings.deleteFallback": "MCP の削除に失敗しました。",
  "integrations.settings.manifestRefreshNotice":
    "{label} MCP のマニフェストを再読み込みしました。",
  "integrations.settings.manifestRefreshFallback":
    "MCP マニフェストを再読み込みできませんでした。",
  "integrations.settings.authRequired": "認証が必要です。{message}",
  "integrations.settings.retry": "再試行",
  "integrations.settings.offline":
    "オフラインです。最後に読み込んだ一覧を表示しています。",
  "integrations.settings.listAria": "登録済み MCP 統合一覧",
  "integrations.settings.listTitle": "登録済み MCP 統合",
  "integrations.settings.addAria": "新しい MCP を登録",
  "integrations.settings.loading":
    "MCP 統合一覧を読み込んでいます。",
  "integrations.settings.empty":
    "登録済みの MCP 統合はありません。+ ボタンからデータソース MCP を登録してください。",

  "integrations.card.manifestRefreshAria":
    "{label} のマニフェストを再読み込み",
  "integrations.card.manifestRefreshTitle": "マニフェストを再読み込み",
  "integrations.card.badgeBundled": "バンドル",
  "integrations.card.badgeUser": "ユーザー",
  "integrations.card.badgeActive": "有効",
  "integrations.card.badgeDisabled": "無効",
  "integrations.card.widgetsCount": "ウィジェット {count}",
  "integrations.card.widgetsNone": "ウィジェットなし",
  "integrations.card.promptsCount": "プロンプト {count}",
  "integrations.card.promptsNone": "プロンプトなし",
  "integrations.card.resourcesCount": "リソース {count}",
  "integrations.card.resourcesNone": "リソースなし",
  "integrations.card.transport": "転送: {summary}",
  "integrations.card.args": "引数: {args}",
  "integrations.card.cwd": "作業ディレクトリ: {cwd}",
  "integrations.card.cwdDefault": "サーバー既定",
  "integrations.card.auth": "認証: {summary}",
  "integrations.card.tokenUrl": "トークン URL: {url}",
  "integrations.card.authorizationUrl": "認可 URL: {url}",
  "integrations.card.secretStored": "シークレット: 保存済み",
  "integrations.card.secretUnset": "シークレット: 未設定",
  "integrations.card.permissions": "権限: {summary}",
  "integrations.card.bundledNote":
    "バンドル MCP は標準で提供されます。有効状態のみ切り替えられます。",
  "integrations.card.oauthStartFallback": "認証を開始できません。",
  "integrations.card.enabledLabel": "有効",
  "integrations.card.oauthStarting": "認証を開始中",
  "integrations.card.oauthStart": "認証を開始",
  "integrations.card.toolsHide": "ツールを隠す",
  "integrations.card.toolsShow": "ツールを表示",
  "integrations.card.widgetsHide": "ウィジェットを隠す",
  "integrations.card.widgetsShow": "ウィジェットを表示",
  "integrations.card.promptsHide": "プロンプトを隠す",
  "integrations.card.promptsShow": "プロンプトを表示",
  "integrations.card.resourcesHide": "リソースを隠す",
  "integrations.card.resourcesShow": "リソースを表示",
  "integrations.card.editClose": "編集を閉じる",
  "integrations.card.editOpen": "編集",
  "integrations.card.delete": "削除",
  "integrations.card.toolsPanelLabel": "{label} のツール一覧",
  "integrations.card.toolsTitle": "利用可能なツール",
  "integrations.card.toolsLoading": "ツール一覧を読み込んでいます。",
  "integrations.card.toolsLoadError": "ツール一覧を読み込めません。",
  "integrations.card.toolsEmptyEnabled":
    "利用可能なツールがありません。サーバー接続と設定を確認してください。",
  "integrations.card.toolsEmptyDisabled":
    "利用可能なツールがありません。有効にするとツールを使用できます。",
  "integrations.card.widgetsPanelLabel": "{label} のウィジェット一覧",
  "integrations.card.widgetsTitle": "利用可能なウィジェット",
  "integrations.card.widgetsLoading":
    "ウィジェット一覧を読み込んでいます。",
  "integrations.card.widgetsLoadError": "ウィジェット一覧を読み込めません。",
  "integrations.card.widgetsDisabled":
    "無効です。有効にするとウィジェットを使用できます。",
  "integrations.card.widgetsEmpty": "利用可能なウィジェットがありません。",
  "integrations.card.promptsPanelLabel": "{label} のプロンプト一覧",
  "integrations.card.promptsTitle": "利用可能なプロンプト",
  "integrations.card.promptsLoading": "プロンプト一覧を読み込んでいます。",
  "integrations.card.promptsLoadError": "プロンプト一覧を読み込めません。",
  "integrations.card.promptsDisabled":
    "無効です。有効にするとプロンプトを使用できます。",
  "integrations.card.promptsEmpty": "利用可能なプロンプトがありません。",
  "integrations.card.resourcesPanelLabel": "{label} のリソース一覧",
  "integrations.card.resourcesTitle": "利用可能なリソース",
  "integrations.card.resourcesLoading": "リソース一覧を読み込んでいます。",
  "integrations.card.resourcesLoadError": "リソース一覧を読み込めません。",
  "integrations.card.resourcesDisabled":
    "無効です。有効にするとリソースを使用できます。",
  "integrations.card.resourcesEmpty": "利用可能なリソースがありません。",
  "integrations.card.resourceTemplates": "リソーステンプレート",

  "integrations.widget.modeTemplate": "テンプレート",
  "integrations.widget.modeGuideline": "ガイドライン",
  "integrations.widget.originAuto": "自動生成",
  "integrations.widget.originMcp": "MCP 提供",

  "integrations.prompt.arguments": "引数: {arguments}",

  "integrations.create.title": "新しい MCP を登録",
  "integrations.create.closeAria": "新しい MCP 登録を閉じる",
  "integrations.create.close": "閉じる",
  "integrations.create.label": "名前",
  "integrations.create.kind": "種類",
  "integrations.create.endpoint": "サーバーアドレス",
  "integrations.create.secretLabel": "シークレット（トークン・パスワード）",
  "integrations.create.secretPlaceholder":
    "サーバーに暗号化して保存（保存後は表示されません）",
  "integrations.create.command": "実行コマンド",
  "integrations.create.args": "引数（1 行に 1 つ）",
  "integrations.create.cwd": "作業ディレクトリ",
  "integrations.create.cwdPlaceholder": "/srv/mcp（許可されたパス）",
  "integrations.create.enabled": "有効",
  "integrations.create.note":
    "登録後すぐに使用できます。ウィジェット対応は自動的に判定されます。",
  "integrations.create.submit": "MCP を登録",
  "integrations.create.submitting": "保存中",

  "integrations.edit.secretLabel":
    "新しいシークレット（空欄なら既存を維持）",
  "integrations.edit.secretPlaceholder": "キー更新時のみ入力",
  "integrations.edit.cwd":
    "作業ディレクトリ（空欄なら既存を維持）",
  "integrations.edit.save": "変更を保存",

  "integrations.auth.summary": "MCP HTTP 認証",
  "integrations.auth.method": "認証方式",
  "integrations.auth.headerName": "Header 名",
  "integrations.auth.queryParamName": "クエリパラメータ名",
  "integrations.auth.flow": "認可フロー",
  "integrations.auth.authorizationUrl": "認可 URL",
  "integrations.auth.tokenUrl": "トークン URL",
  "integrations.auth.clientId": "クライアント ID",
  "integrations.auth.scope": "スコープ（任意）",
  "integrations.auth.clearStoredSecret": "保存済みシークレットを削除",
  "integrations.auth.note":
    "シークレットはサーバーに暗号化して保存され、保存後は再表示されません。",
  "integrations.auth.noteOAuth2":
    "OAuth2 項目を空欄にすると、サーバーが自動的に設定します。シークレットはサーバーに暗号化して保存され、保存後は再表示されません。",
};

const integrationsZhCN: Record<IntegrationsMessageKey, string> = {
  "integrations.kind.mcpHttp": "MCP · Streamable HTTP",
  "integrations.kind.mcpStdio": "MCP · STDIO",
  "integrations.kind.native": "原生适配器",

  "integrations.authType.none": "无认证",
  "integrations.authType.bearer": "Bearer 令牌",
  "integrations.authType.header": "自定义 Header",
  "integrations.authType.query": "查询参数",
  "integrations.authType.oauth2": "OAuth2",

  "integrations.oauthFlow.clientCredentials": "客户端凭据",
  "integrations.oauthFlow.authorizationCode": "授权码 (PKCE)",

  "integrations.effect.serverRead": "服务器读取",
  "integrations.effect.knowledgeRead": "知识读取",
  "integrations.effect.webSearch": "网页搜索",
  "integrations.effect.weatherRead": "天气读取",
  "integrations.effect.serverWrite": "服务器写入",
  "integrations.effect.emailRead": "邮件读取",
  "integrations.effect.emailWrite": "邮件写入",
  "integrations.effect.emailDelete": "邮件删除",
  "integrations.effect.emailMove": "邮件移动",
  "integrations.effect.payment": "支付",
  "integrations.effect.shell": "Shell",
  "integrations.effect.dockerSocket": "Docker 套接字",
  "integrations.effect.calendarRead": "日程读取",
  "integrations.effect.calendarWrite": "日程写入",
  "integrations.effect.taskRead": "任务读取",
  "integrations.effect.taskWrite": "任务写入",
  "integrations.effect.taskDelete": "任务删除",
  "integrations.effect.reminderWrite": "提醒写入",
  "integrations.effect.documentRead": "文档读取",
  "integrations.effect.documentWrite": "文档写入",
  "integrations.effect.smartHomeRead": "智能家居读取",
  "integrations.effect.smartHomeWrite": "智能家居写入",
  "integrations.effect.messageSend": "发送消息",
  "integrations.effect.userMcp": "用户 MCP",

  "integrations.errorCode.integrationMissing": "找不到请求的 MCP 集成。",
  "integrations.errorCode.integrationLabelConflict": "已存在同名 MCP 集成。",
  "integrations.errorCode.commandNotAllowed":
    "无法使用 STDIO 执行命令。请检查服务器设置。",
  "integrations.errorCode.cwdNotAllowed":
    "无法使用 STDIO 工作目录。请检查服务器设置。",
  "integrations.errorCode.endpointNotAllowed":
    "无法使用 MCP 服务器地址。请确认是否为 HTTPS 地址。",
  "integrations.errorCode.authNotAllowed": "仅可为 MCP HTTP 集成设置认证。",
  "integrations.errorCode.secretRequired": "请输入认证方式所需的密钥值。",
  "integrations.errorCode.authHeaderRequired": "请检查认证标头名称。",
  "integrations.errorCode.authQueryParamRequired": "请检查认证查询参数名称。",
  "integrations.errorCode.oauth2TokenUrlRequired": "请输入令牌 URL。",
  "integrations.errorCode.oauth2TokenUrlInvalid": "令牌 URL 必须为 HTTPS。",
  "integrations.errorCode.oauth2AuthorizationUrlRequired": "请输入授权 URL。",
  "integrations.errorCode.oauth2AuthorizationUrlInvalid": "授权 URL 必须为 HTTPS。",
  "integrations.errorCode.oauth2ClientIdRequired": "请输入客户端 ID。",
  "integrations.errorCode.oauthDiscoveryFailed":
    "未能自动找到 MCP 服务器的 OAuth 设置。",
  "integrations.errorCode.oauthRegistrationFailed": "未能自动注册 OAuth 客户端。",
  "integrations.errorCode.oauthNotConfigured": "认证设置尚未完成。",
  "integrations.errorCode.oauthStateInvalid": "认证状态无效或已过期。",
  "integrations.errorCode.oauthExchangeFailed": "令牌交换失败。",
  "integrations.errorCode.oauthNotAuthorized":
    "需要认证。请在集成页面开始认证。",
  "integrations.errorCode.oauthTokenRefreshFailed":
    "未能刷新令牌。请重新认证。",
  "integrations.errorCode.integrationDisabled": "该 MCP 集成已禁用。",
  "integrations.errorCode.secretMissing":
    "未保存 MCP 认证密钥。请重新输入密钥值。",
  "integrations.errorCode.discoveryFailed":
    "未能从 MCP 服务器获取工具列表。",
  "integrations.errorCode.templateInvalid": "小组件模板格式不正确。",
  "integrations.errorCode.templateTooLarge": "小组件模板超出允许大小。",
  "integrations.errorCode.templateRequired": "需要小组件模板。",
  "integrations.errorCode.guidelineRequired": "需要小组件指南。",
  "integrations.errorCode.guidelineTooLarge": "小组件指南超出允许大小。",
  "integrations.errorCode.paramsSchemaInvalid": "小组件参数架构不正确。",
  "integrations.errorCode.paramsSchemaTooLarge":
    "小组件参数架构超出允许大小。",
  "integrations.errorCode.integrationStorageUnavailable":
    "无法连接到 MCP 集成存储。",
  "integrations.errorCode.invalidRequest": "请检查输入值。",
  "integrations.errorCode.mailMcpExecutableUnavailable":
    "无法使用邮件 MCP 可执行文件。请检查服务器安装状态。",
  "integrations.errorCode.mailMcpConfigUnavailable":
    "无法使用邮件 MCP 配置文件。请检查服务器安装状态。",
  "integrations.errorCode.mailMcpManagedFieldsImmutable":
    "邮件 MCP 集成的执行设置由服务器管理，无法更改。",
  "integrations.errorCode.notMailMcpIntegration":
    "只能修改邮件 MCP 集成。",

  "integrations.mailMcp.label": "邮件 MCP",
  "integrations.mailMcp.add": "添加邮件 MCP",
  "integrations.mailMcp.loading": "正在加载邮件 MCP 集成。",

  "integrations.error.requestFailed": "无法处理 MCP 集成请求。",

  "integrations.bundled.clock": "时钟",
  "integrations.bundled.calendar": "日历",
  "integrations.bundled.schedule": "日程",

  "integrations.tools.none": "无工具",
  "integrations.tools.summary": "{count} 个工具 · {effects}",

  "integrations.transport.endpointUnset": "(未设置服务器地址)",
  "integrations.transport.commandUnset": "(未设置执行命令)",
  "integrations.transport.nativeAdapter": "服务器内置适配器",

  "integrations.settings.loadFallback": "无法加载 MCP 集成列表。",
  "integrations.settings.oauthSuccess":
    "认证已完成。正在重新加载工具列表。",
  "integrations.settings.oauthFailed": "未能完成认证。",
  "integrations.settings.createNotice": "已注册 {label} MCP。现在即可使用。",
  "integrations.settings.createFallback": "注册 MCP 集成失败。",
  "integrations.settings.savedUnverified":
    "{message} 集成已保存，但无法验证设置。请检查设置后重新启用。",
  "integrations.settings.enabledNotice": "已启用 {label} MCP。现在即可使用。",
  "integrations.settings.disabledNotice":
    "已禁用 {label} MCP。工具和小组件不会被调用。",
  "integrations.settings.savedNotice": "已保存 {label} MCP 设置。",
  "integrations.settings.saveFallback": "保存 MCP 设置失败。",
  "integrations.settings.deleteNotice": "已删除 {label} MCP。",
  "integrations.settings.deleteFallback": "删除 MCP 失败。",
  "integrations.settings.manifestRefreshNotice":
    "已重新读取 {label} MCP 的清单。",
  "integrations.settings.manifestRefreshFallback":
    "未能重新读取 MCP 清单。",
  "integrations.settings.authRequired": "需要认证。{message}",
  "integrations.settings.retry": "重试",
  "integrations.settings.offline":
    "当前处于离线状态。正在显示上次加载的列表。",
  "integrations.settings.listAria": "已注册的 MCP 集成列表",
  "integrations.settings.listTitle": "已注册的 MCP 集成",
  "integrations.settings.addAria": "注册新 MCP",
  "integrations.settings.loading": "正在加载 MCP 集成列表。",
  "integrations.settings.empty":
    "没有已注册的 MCP 集成。请使用 + 按钮注册数据源 MCP。",

  "integrations.card.manifestRefreshAria": "重新读取 {label} 的清单",
  "integrations.card.manifestRefreshTitle": "重新读取清单",
  "integrations.card.badgeBundled": "内置",
  "integrations.card.badgeUser": "用户",
  "integrations.card.badgeActive": "已启用",
  "integrations.card.badgeDisabled": "已禁用",
  "integrations.card.widgetsCount": "小组件 {count}",
  "integrations.card.widgetsNone": "无小组件",
  "integrations.card.promptsCount": "提示词 {count}",
  "integrations.card.promptsNone": "无提示词",
  "integrations.card.resourcesCount": "资源 {count}",
  "integrations.card.resourcesNone": "无资源",
  "integrations.card.transport": "传输: {summary}",
  "integrations.card.args": "参数: {args}",
  "integrations.card.cwd": "工作目录: {cwd}",
  "integrations.card.cwdDefault": "服务器默认",
  "integrations.card.auth": "认证: {summary}",
  "integrations.card.tokenUrl": "令牌 URL: {url}",
  "integrations.card.authorizationUrl": "授权 URL: {url}",
  "integrations.card.secretStored": "密钥值: 已保存",
  "integrations.card.secretUnset": "密钥值: 未设置",
  "integrations.card.permissions": "权限: {summary}",
  "integrations.card.bundledNote":
    "内置 MCP 为默认提供。只能切换启用状态。",
  "integrations.card.oauthStartFallback": "无法开始认证。",
  "integrations.card.enabledLabel": "启用",
  "integrations.card.oauthStarting": "正在开始认证",
  "integrations.card.oauthStart": "开始认证",
  "integrations.card.toolsHide": "隐藏工具",
  "integrations.card.toolsShow": "查看工具",
  "integrations.card.widgetsHide": "隐藏小组件",
  "integrations.card.widgetsShow": "查看小组件",
  "integrations.card.promptsHide": "隐藏提示词",
  "integrations.card.promptsShow": "查看提示词",
  "integrations.card.resourcesHide": "隐藏资源",
  "integrations.card.resourcesShow": "查看资源",
  "integrations.card.editClose": "关闭编辑",
  "integrations.card.editOpen": "编辑",
  "integrations.card.delete": "删除",
  "integrations.card.toolsPanelLabel": "{label} 工具列表",
  "integrations.card.toolsTitle": "可用工具",
  "integrations.card.toolsLoading": "正在加载工具列表。",
  "integrations.card.toolsLoadError": "无法加载工具列表。",
  "integrations.card.toolsEmptyEnabled":
    "没有可用工具。请检查服务器连接和设置。",
  "integrations.card.toolsEmptyDisabled":
    "没有可用工具。启用后即可使用工具。",
  "integrations.card.widgetsPanelLabel": "{label} 小组件列表",
  "integrations.card.widgetsTitle": "可用小组件",
  "integrations.card.widgetsLoading": "正在加载小组件列表。",
  "integrations.card.widgetsLoadError": "无法加载小组件列表。",
  "integrations.card.widgetsDisabled": "已禁用。启用后即可使用小组件。",
  "integrations.card.widgetsEmpty": "没有可用小组件。",
  "integrations.card.promptsPanelLabel": "{label} 提示词列表",
  "integrations.card.promptsTitle": "可用提示词",
  "integrations.card.promptsLoading": "正在加载提示词列表。",
  "integrations.card.promptsLoadError": "无法加载提示词列表。",
  "integrations.card.promptsDisabled": "已禁用。启用后即可使用提示词。",
  "integrations.card.promptsEmpty": "没有可用提示词。",
  "integrations.card.resourcesPanelLabel": "{label} 资源列表",
  "integrations.card.resourcesTitle": "可用资源",
  "integrations.card.resourcesLoading": "正在加载资源列表。",
  "integrations.card.resourcesLoadError": "无法加载资源列表。",
  "integrations.card.resourcesDisabled": "已禁用。启用后即可使用资源。",
  "integrations.card.resourcesEmpty": "没有可用资源。",
  "integrations.card.resourceTemplates": "资源模板",

  "integrations.widget.modeTemplate": "模板",
  "integrations.widget.modeGuideline": "指南",
  "integrations.widget.originAuto": "自动生成",
  "integrations.widget.originMcp": "MCP 提供",

  "integrations.prompt.arguments": "参数: {arguments}",

  "integrations.create.title": "注册新 MCP",
  "integrations.create.closeAria": "关闭注册新 MCP",
  "integrations.create.close": "关闭",
  "integrations.create.label": "名称",
  "integrations.create.kind": "类型",
  "integrations.create.endpoint": "服务器地址",
  "integrations.create.secretLabel": "密钥值（令牌·密码）",
  "integrations.create.secretPlaceholder":
    "由服务器加密保存（保存后不再显示）",
  "integrations.create.command": "执行命令",
  "integrations.create.args": "参数（每行一个）",
  "integrations.create.cwd": "工作目录",
  "integrations.create.cwdPlaceholder": "/srv/mcp（允许的路径）",
  "integrations.create.enabled": "启用",
  "integrations.create.note":
    "注册后即可使用。小组件支持将自动判断。",
  "integrations.create.submit": "注册 MCP",
  "integrations.create.submitting": "保存中",

  "integrations.edit.secretLabel": "新密钥值（留空则保留现有值）",
  "integrations.edit.secretPlaceholder": "仅在轮换密钥时输入",
  "integrations.edit.cwd": "工作目录（留空则保留现有值）",
  "integrations.edit.save": "保存更改",

  "integrations.auth.summary": "MCP HTTP 认证",
  "integrations.auth.method": "认证方式",
  "integrations.auth.headerName": "Header 名称",
  "integrations.auth.queryParamName": "查询参数名称",
  "integrations.auth.flow": "授权流程",
  "integrations.auth.authorizationUrl": "授权 URL",
  "integrations.auth.tokenUrl": "令牌 URL",
  "integrations.auth.clientId": "客户端 ID",
  "integrations.auth.scope": "权限范围（可选）",
  "integrations.auth.clearStoredSecret": "删除已保存的密钥值",
  "integrations.auth.note":
    "密钥值由服务器加密保存，保存后不会再次显示。",
  "integrations.auth.noteOAuth2":
    "留空 OAuth2 项目时，服务器会自动配置。密钥值由服务器加密保存，保存后不会再次显示。",
};

const integrationsZhTW: Record<IntegrationsMessageKey, string> = {
  "integrations.kind.mcpHttp": "MCP · Streamable HTTP",
  "integrations.kind.mcpStdio": "MCP · STDIO",
  "integrations.kind.native": "原生轉接器",

  "integrations.authType.none": "無驗證",
  "integrations.authType.bearer": "Bearer 權杖",
  "integrations.authType.header": "自訂 Header",
  "integrations.authType.query": "查詢參數",
  "integrations.authType.oauth2": "OAuth2",

  "integrations.oauthFlow.clientCredentials": "用戶端憑證",
  "integrations.oauthFlow.authorizationCode": "授權碼 (PKCE)",

  "integrations.effect.serverRead": "伺服器讀取",
  "integrations.effect.knowledgeRead": "知識讀取",
  "integrations.effect.webSearch": "網頁搜尋",
  "integrations.effect.weatherRead": "天氣讀取",
  "integrations.effect.serverWrite": "伺服器寫入",
  "integrations.effect.emailRead": "郵件讀取",
  "integrations.effect.emailWrite": "郵件寫入",
  "integrations.effect.emailDelete": "郵件刪除",
  "integrations.effect.emailMove": "郵件移動",
  "integrations.effect.payment": "付款",
  "integrations.effect.shell": "Shell",
  "integrations.effect.dockerSocket": "Docker 通訊端",
  "integrations.effect.calendarRead": "行程讀取",
  "integrations.effect.calendarWrite": "行程寫入",
  "integrations.effect.taskRead": "任務讀取",
  "integrations.effect.taskWrite": "任務寫入",
  "integrations.effect.taskDelete": "任務刪除",
  "integrations.effect.reminderWrite": "提醒寫入",
  "integrations.effect.documentRead": "文件讀取",
  "integrations.effect.documentWrite": "文件寫入",
  "integrations.effect.smartHomeRead": "智慧家庭讀取",
  "integrations.effect.smartHomeWrite": "智慧家庭寫入",
  "integrations.effect.messageSend": "傳送訊息",
  "integrations.effect.userMcp": "使用者 MCP",

  "integrations.errorCode.integrationMissing": "找不到要求的 MCP 整合。",
  "integrations.errorCode.integrationLabelConflict": "已存在同名 MCP 整合。",
  "integrations.errorCode.commandNotAllowed":
    "無法使用 STDIO 執行命令。請檢查伺服器設定。",
  "integrations.errorCode.cwdNotAllowed":
    "無法使用 STDIO 工作目錄。請檢查伺服器設定。",
  "integrations.errorCode.endpointNotAllowed":
    "無法使用 MCP 伺服器位址。請確認是否為 HTTPS 位址。",
  "integrations.errorCode.authNotAllowed": "僅可為 MCP HTTP 整合設定驗證。",
  "integrations.errorCode.secretRequired": "請輸入驗證方式所需的密鑰值。",
  "integrations.errorCode.authHeaderRequired": "請檢查驗證標頭名稱。",
  "integrations.errorCode.authQueryParamRequired": "請檢查驗證查詢參數名稱。",
  "integrations.errorCode.oauth2TokenUrlRequired": "請輸入權杖 URL。",
  "integrations.errorCode.oauth2TokenUrlInvalid": "權杖 URL 必須為 HTTPS。",
  "integrations.errorCode.oauth2AuthorizationUrlRequired": "請輸入授權 URL。",
  "integrations.errorCode.oauth2AuthorizationUrlInvalid": "授權 URL 必須為 HTTPS。",
  "integrations.errorCode.oauth2ClientIdRequired": "請輸入用戶端 ID。",
  "integrations.errorCode.oauthDiscoveryFailed":
    "未能自動找到 MCP 伺服器的 OAuth 設定。",
  "integrations.errorCode.oauthRegistrationFailed": "未能自動註冊 OAuth 用戶端。",
  "integrations.errorCode.oauthNotConfigured": "驗證設定尚未完成。",
  "integrations.errorCode.oauthStateInvalid": "驗證狀態無效或已過期。",
  "integrations.errorCode.oauthExchangeFailed": "權杖交換失敗。",
  "integrations.errorCode.oauthNotAuthorized":
    "需要驗證。請在整合頁面開始驗證。",
  "integrations.errorCode.oauthTokenRefreshFailed":
    "未能重新整理權杖。請重新驗證。",
  "integrations.errorCode.integrationDisabled": "此 MCP 整合已停用。",
  "integrations.errorCode.secretMissing":
    "未儲存 MCP 驗證密鑰。請重新輸入密鑰值。",
  "integrations.errorCode.discoveryFailed":
    "未能從 MCP 伺服器取得工具清單。",
  "integrations.errorCode.templateInvalid": "小工具範本格式不正確。",
  "integrations.errorCode.templateTooLarge": "小工具範本超出允許大小。",
  "integrations.errorCode.templateRequired": "需要小工具範本。",
  "integrations.errorCode.guidelineRequired": "需要小工具指南。",
  "integrations.errorCode.guidelineTooLarge": "小工具指南超出允許大小。",
  "integrations.errorCode.paramsSchemaInvalid": "小工具參數結構描述不正確。",
  "integrations.errorCode.paramsSchemaTooLarge":
    "小工具參數結構描述超出允許大小。",
  "integrations.errorCode.integrationStorageUnavailable":
    "無法連線到 MCP 整合儲存區。",
  "integrations.errorCode.invalidRequest": "請檢查輸入值。",
  "integrations.errorCode.mailMcpExecutableUnavailable":
    "無法使用郵件 MCP 執行檔。請檢查伺服器安裝狀態。",
  "integrations.errorCode.mailMcpConfigUnavailable":
    "無法使用郵件 MCP 設定檔。請檢查伺服器安裝狀態。",
  "integrations.errorCode.mailMcpManagedFieldsImmutable":
    "郵件 MCP 整合的執行設定由伺服器管理，無法變更。",
  "integrations.errorCode.notMailMcpIntegration":
    "只能修改郵件 MCP 整合。",

  "integrations.mailMcp.label": "郵件 MCP",
  "integrations.mailMcp.add": "新增郵件 MCP",
  "integrations.mailMcp.loading": "正在載入郵件 MCP 整合。",

  "integrations.error.requestFailed": "無法處理 MCP 整合要求。",

  "integrations.bundled.clock": "時鐘",
  "integrations.bundled.calendar": "日曆",
  "integrations.bundled.schedule": "行程",

  "integrations.tools.none": "無工具",
  "integrations.tools.summary": "{count} 個工具 · {effects}",

  "integrations.transport.endpointUnset": "(未設定伺服器位址)",
  "integrations.transport.commandUnset": "(未設定執行命令)",
  "integrations.transport.nativeAdapter": "伺服器內建轉接器",

  "integrations.settings.loadFallback": "無法載入 MCP 整合清單。",
  "integrations.settings.oauthSuccess":
    "驗證已完成。正在重新載入工具清單。",
  "integrations.settings.oauthFailed": "未能完成驗證。",
  "integrations.settings.createNotice": "已註冊 {label} MCP。現在即可使用。",
  "integrations.settings.createFallback": "註冊 MCP 整合失敗。",
  "integrations.settings.savedUnverified":
    "{message} 整合已儲存，但無法驗證設定。請檢查設定後重新啟用。",
  "integrations.settings.enabledNotice": "已啟用 {label} MCP。現在即可使用。",
  "integrations.settings.disabledNotice":
    "已停用 {label} MCP。工具和小工具不會被呼叫。",
  "integrations.settings.savedNotice": "已儲存 {label} MCP 設定。",
  "integrations.settings.saveFallback": "儲存 MCP 設定失敗。",
  "integrations.settings.deleteNotice": "已刪除 {label} MCP。",
  "integrations.settings.deleteFallback": "刪除 MCP 失敗。",
  "integrations.settings.manifestRefreshNotice":
    "已重新讀取 {label} MCP 的資訊清單。",
  "integrations.settings.manifestRefreshFallback":
    "未能重新讀取 MCP 資訊清單。",
  "integrations.settings.authRequired": "需要驗證。{message}",
  "integrations.settings.retry": "重試",
  "integrations.settings.offline":
    "目前處於離線狀態。正在顯示上次載入的清單。",
  "integrations.settings.listAria": "已註冊的 MCP 整合清單",
  "integrations.settings.listTitle": "已註冊的 MCP 整合",
  "integrations.settings.addAria": "註冊新 MCP",
  "integrations.settings.loading": "正在載入 MCP 整合清單。",
  "integrations.settings.empty":
    "沒有已註冊的 MCP 整合。請使用 + 按鈕註冊資料來源 MCP。",

  "integrations.card.manifestRefreshAria": "重新讀取 {label} 的資訊清單",
  "integrations.card.manifestRefreshTitle": "重新讀取資訊清單",
  "integrations.card.badgeBundled": "內建",
  "integrations.card.badgeUser": "使用者",
  "integrations.card.badgeActive": "已啟用",
  "integrations.card.badgeDisabled": "已停用",
  "integrations.card.widgetsCount": "小工具 {count}",
  "integrations.card.widgetsNone": "無小工具",
  "integrations.card.promptsCount": "提示詞 {count}",
  "integrations.card.promptsNone": "無提示詞",
  "integrations.card.resourcesCount": "資源 {count}",
  "integrations.card.resourcesNone": "無資源",
  "integrations.card.transport": "傳輸: {summary}",
  "integrations.card.args": "參數: {args}",
  "integrations.card.cwd": "工作目錄: {cwd}",
  "integrations.card.cwdDefault": "伺服器預設",
  "integrations.card.auth": "驗證: {summary}",
  "integrations.card.tokenUrl": "權杖 URL: {url}",
  "integrations.card.authorizationUrl": "授權 URL: {url}",
  "integrations.card.secretStored": "密鑰值: 已儲存",
  "integrations.card.secretUnset": "密鑰值: 未設定",
  "integrations.card.permissions": "權限: {summary}",
  "integrations.card.bundledNote":
    "內建 MCP 為預設提供。僅能切換啟用狀態。",
  "integrations.card.oauthStartFallback": "無法開始驗證。",
  "integrations.card.enabledLabel": "啟用",
  "integrations.card.oauthStarting": "正在開始驗證",
  "integrations.card.oauthStart": "開始驗證",
  "integrations.card.toolsHide": "隱藏工具",
  "integrations.card.toolsShow": "檢視工具",
  "integrations.card.widgetsHide": "隱藏小工具",
  "integrations.card.widgetsShow": "檢視小工具",
  "integrations.card.promptsHide": "隱藏提示詞",
  "integrations.card.promptsShow": "檢視提示詞",
  "integrations.card.resourcesHide": "隱藏資源",
  "integrations.card.resourcesShow": "檢視資源",
  "integrations.card.editClose": "關閉編輯",
  "integrations.card.editOpen": "編輯",
  "integrations.card.delete": "刪除",
  "integrations.card.toolsPanelLabel": "{label} 工具清單",
  "integrations.card.toolsTitle": "可用工具",
  "integrations.card.toolsLoading": "正在載入工具清單。",
  "integrations.card.toolsLoadError": "無法載入工具清單。",
  "integrations.card.toolsEmptyEnabled":
    "沒有可用工具。請檢查伺服器連線與設定。",
  "integrations.card.toolsEmptyDisabled":
    "沒有可用工具。啟用後即可使用工具。",
  "integrations.card.widgetsPanelLabel": "{label} 小工具清單",
  "integrations.card.widgetsTitle": "可用小工具",
  "integrations.card.widgetsLoading": "正在載入小工具清單。",
  "integrations.card.widgetsLoadError": "無法載入小工具清單。",
  "integrations.card.widgetsDisabled": "已停用。啟用後即可使用小工具。",
  "integrations.card.widgetsEmpty": "沒有可用小工具。",
  "integrations.card.promptsPanelLabel": "{label} 提示詞清單",
  "integrations.card.promptsTitle": "可用提示詞",
  "integrations.card.promptsLoading": "正在載入提示詞清單。",
  "integrations.card.promptsLoadError": "無法載入提示詞清單。",
  "integrations.card.promptsDisabled": "已停用。啟用後即可使用提示詞。",
  "integrations.card.promptsEmpty": "沒有可用提示詞。",
  "integrations.card.resourcesPanelLabel": "{label} 資源清單",
  "integrations.card.resourcesTitle": "可用資源",
  "integrations.card.resourcesLoading": "正在載入資源清單。",
  "integrations.card.resourcesLoadError": "無法載入資源清單。",
  "integrations.card.resourcesDisabled": "已停用。啟用後即可使用資源。",
  "integrations.card.resourcesEmpty": "沒有可用資源。",
  "integrations.card.resourceTemplates": "資源範本",

  "integrations.widget.modeTemplate": "範本",
  "integrations.widget.modeGuideline": "指南",
  "integrations.widget.originAuto": "自動產生",
  "integrations.widget.originMcp": "MCP 提供",

  "integrations.prompt.arguments": "參數: {arguments}",

  "integrations.create.title": "註冊新 MCP",
  "integrations.create.closeAria": "關閉註冊新 MCP",
  "integrations.create.close": "關閉",
  "integrations.create.label": "名稱",
  "integrations.create.kind": "類型",
  "integrations.create.endpoint": "伺服器位址",
  "integrations.create.secretLabel": "密鑰值（權杖·密碼）",
  "integrations.create.secretPlaceholder":
    "由伺服器加密儲存（儲存後不再顯示）",
  "integrations.create.command": "執行命令",
  "integrations.create.args": "參數（每行一個）",
  "integrations.create.cwd": "工作目錄",
  "integrations.create.cwdPlaceholder": "/srv/mcp（允許的路徑）",
  "integrations.create.enabled": "啟用",
  "integrations.create.note":
    "註冊後即可使用。小工具支援將自動判斷。",
  "integrations.create.submit": "註冊 MCP",
  "integrations.create.submitting": "儲存中",

  "integrations.edit.secretLabel": "新密鑰值（留空則保留現有值）",
  "integrations.edit.secretPlaceholder": "僅在輪換密鑰時輸入",
  "integrations.edit.cwd": "工作目錄（留空則保留現有值）",
  "integrations.edit.save": "儲存變更",

  "integrations.auth.summary": "MCP HTTP 驗證",
  "integrations.auth.method": "驗證方式",
  "integrations.auth.headerName": "Header 名稱",
  "integrations.auth.queryParamName": "查詢參數名稱",
  "integrations.auth.flow": "授權流程",
  "integrations.auth.authorizationUrl": "授權 URL",
  "integrations.auth.tokenUrl": "權杖 URL",
  "integrations.auth.clientId": "用戶端 ID",
  "integrations.auth.scope": "權限範圍（選填）",
  "integrations.auth.clearStoredSecret": "刪除已儲存的密鑰值",
  "integrations.auth.note":
    "密鑰值由伺服器加密儲存，儲存後不會再次顯示。",
  "integrations.auth.noteOAuth2":
    "留空 OAuth2 項目時，伺服器會自動設定。密鑰值由伺服器加密儲存，儲存後不會再次顯示。",
};

const integrationsEn: Record<IntegrationsMessageKey, string> = {
  "integrations.kind.mcpHttp": "MCP · Streamable HTTP",
  "integrations.kind.mcpStdio": "MCP · STDIO",
  "integrations.kind.native": "Native adapter",

  "integrations.authType.none": "No authentication",
  "integrations.authType.bearer": "Bearer token",
  "integrations.authType.header": "Custom header",
  "integrations.authType.query": "Query parameter",
  "integrations.authType.oauth2": "OAuth2",

  "integrations.oauthFlow.clientCredentials": "Client Credentials",
  "integrations.oauthFlow.authorizationCode": "Authorization Code (PKCE)",

  "integrations.effect.serverRead": "Server read",
  "integrations.effect.knowledgeRead": "Knowledge read",
  "integrations.effect.webSearch": "Web search",
  "integrations.effect.weatherRead": "Weather read",
  "integrations.effect.serverWrite": "Server write",
  "integrations.effect.emailRead": "Email read",
  "integrations.effect.emailWrite": "Email write",
  "integrations.effect.emailDelete": "Email delete",
  "integrations.effect.emailMove": "Email move",
  "integrations.effect.payment": "Payment",
  "integrations.effect.shell": "Shell",
  "integrations.effect.dockerSocket": "Docker socket",
  "integrations.effect.calendarRead": "Calendar read",
  "integrations.effect.calendarWrite": "Calendar write",
  "integrations.effect.taskRead": "Task read",
  "integrations.effect.taskWrite": "Task write",
  "integrations.effect.taskDelete": "Task delete",
  "integrations.effect.reminderWrite": "Reminder write",
  "integrations.effect.documentRead": "Document read",
  "integrations.effect.documentWrite": "Document write",
  "integrations.effect.smartHomeRead": "Smart home read",
  "integrations.effect.smartHomeWrite": "Smart home write",
  "integrations.effect.messageSend": "Send message",
  "integrations.effect.userMcp": "User MCP",

  "integrations.errorCode.integrationMissing":
    "The requested MCP integration was not found.",
  "integrations.errorCode.integrationLabelConflict":
    "An MCP integration with the same name already exists.",
  "integrations.errorCode.commandNotAllowed":
    "The STDIO command cannot be used. Check the server settings.",
  "integrations.errorCode.cwdNotAllowed":
    "The STDIO working directory cannot be used. Check the server settings.",
  "integrations.errorCode.endpointNotAllowed":
    "The MCP server address cannot be used. Check that it is an HTTPS address.",
  "integrations.errorCode.authNotAllowed":
    "Authentication can only be set for MCP HTTP integrations.",
  "integrations.errorCode.secretRequired":
    "Enter the secret required for the authentication method.",
  "integrations.errorCode.authHeaderRequired":
    "Check the authentication header name.",
  "integrations.errorCode.authQueryParamRequired":
    "Check the authentication query parameter name.",
  "integrations.errorCode.oauth2TokenUrlRequired": "Enter the token URL.",
  "integrations.errorCode.oauth2TokenUrlInvalid":
    "The token URL must use HTTPS.",
  "integrations.errorCode.oauth2AuthorizationUrlRequired":
    "Enter the authorization URL.",
  "integrations.errorCode.oauth2AuthorizationUrlInvalid":
    "The authorization URL must use HTTPS.",
  "integrations.errorCode.oauth2ClientIdRequired": "Enter the client ID.",
  "integrations.errorCode.oauthDiscoveryFailed":
    "Could not automatically find the MCP server's OAuth configuration.",
  "integrations.errorCode.oauthRegistrationFailed":
    "Could not automatically register the OAuth client.",
  "integrations.errorCode.oauthNotConfigured":
    "Authentication setup is not complete.",
  "integrations.errorCode.oauthStateInvalid":
    "The authentication state is invalid or has expired.",
  "integrations.errorCode.oauthExchangeFailed": "Token exchange failed.",
  "integrations.errorCode.oauthNotAuthorized":
    "Authentication is required. Start authentication from the integrations screen.",
  "integrations.errorCode.oauthTokenRefreshFailed":
    "Could not refresh the token. Authenticate again.",
  "integrations.errorCode.integrationDisabled":
    "This MCP integration is disabled.",
  "integrations.errorCode.secretMissing":
    "The MCP authentication secret is not stored. Enter the secret again.",
  "integrations.errorCode.discoveryFailed":
    "Could not retrieve the tool list from the MCP server.",
  "integrations.errorCode.templateInvalid":
    "The widget template format is invalid.",
  "integrations.errorCode.templateTooLarge":
    "The widget template exceeds the allowed size.",
  "integrations.errorCode.templateRequired": "A widget template is required.",
  "integrations.errorCode.guidelineRequired":
    "A widget guideline is required.",
  "integrations.errorCode.guidelineTooLarge":
    "The widget guideline exceeds the allowed size.",
  "integrations.errorCode.paramsSchemaInvalid":
    "The widget parameter schema is invalid.",
  "integrations.errorCode.paramsSchemaTooLarge":
    "The widget parameter schema exceeds the allowed size.",
  "integrations.errorCode.integrationStorageUnavailable":
    "Unable to connect to the MCP integration storage.",
  "integrations.errorCode.invalidRequest": "Check the input values.",
  "integrations.errorCode.mailMcpExecutableUnavailable":
    "The mail MCP executable is unavailable. Check the server installation.",
  "integrations.errorCode.mailMcpConfigUnavailable":
    "The mail MCP configuration file is unavailable. Check the server installation.",
  "integrations.errorCode.mailMcpManagedFieldsImmutable":
    "The mail MCP integration execution settings are managed by the server and cannot be changed.",
  "integrations.errorCode.notMailMcpIntegration":
    "Only mail MCP integrations can be edited.",

  "integrations.mailMcp.label": "Mail MCP",
  "integrations.mailMcp.add": "Add mail MCP",
  "integrations.mailMcp.loading": "Loading mail MCP integrations.",

  "integrations.error.requestFailed":
    "Unable to process the MCP integration request.",

  "integrations.bundled.clock": "Clock",
  "integrations.bundled.calendar": "Calendar",
  "integrations.bundled.schedule": "Schedule",

  "integrations.tools.none": "No tools",
  "integrations.tools.summary": "{count} tools · {effects}",

  "integrations.transport.endpointUnset": "(Server address not set)",
  "integrations.transport.commandUnset": "(Command not set)",
  "integrations.transport.nativeAdapter": "Server built-in adapter",

  "integrations.settings.loadFallback":
    "Unable to load the MCP integration list.",
  "integrations.settings.oauthSuccess":
    "Authentication complete. Reloading the tool list.",
  "integrations.settings.oauthFailed": "Unable to complete authentication.",
  "integrations.settings.createNotice":
    "Registered {label} MCP. You can use it right away.",
  "integrations.settings.createFallback":
    "Failed to register the MCP integration.",
  "integrations.settings.savedUnverified":
    "{message} The integration was saved, but its settings could not be verified. Check the settings and enable it again.",
  "integrations.settings.enabledNotice":
    "Enabled {label} MCP. You can use it right away.",
  "integrations.settings.disabledNotice":
    "Disabled {label} MCP. Tools and widgets will not be called.",
  "integrations.settings.savedNotice": "Saved {label} MCP settings.",
  "integrations.settings.saveFallback": "Failed to save MCP settings.",
  "integrations.settings.deleteNotice": "Deleted {label} MCP.",
  "integrations.settings.deleteFallback":
    "Failed to delete the MCP integration.",
  "integrations.settings.manifestRefreshNotice":
    "Reloaded the manifest for {label} MCP.",
  "integrations.settings.manifestRefreshFallback":
    "Could not reload the MCP manifest.",
  "integrations.settings.authRequired": "Authentication required. {message}",
  "integrations.settings.retry": "Retry",
  "integrations.settings.offline":
    "You are offline. Showing the last loaded list.",
  "integrations.settings.listAria": "Registered MCP integrations",
  "integrations.settings.listTitle": "Registered MCP integrations",
  "integrations.settings.addAria": "Register new MCP",
  "integrations.settings.loading": "Loading the MCP integration list.",
  "integrations.settings.empty":
    "No MCP integrations are registered. Use the + button to register a data source MCP.",

  "integrations.card.manifestRefreshAria": "Reload {label} manifest",
  "integrations.card.manifestRefreshTitle": "Reload manifest",
  "integrations.card.badgeBundled": "Bundled",
  "integrations.card.badgeUser": "User",
  "integrations.card.badgeActive": "Enabled",
  "integrations.card.badgeDisabled": "Disabled",
  "integrations.card.widgetsCount": "Widgets {count}",
  "integrations.card.widgetsNone": "No widgets",
  "integrations.card.promptsCount": "Prompts {count}",
  "integrations.card.promptsNone": "No prompts",
  "integrations.card.resourcesCount": "Resources {count}",
  "integrations.card.resourcesNone": "No resources",
  "integrations.card.transport": "Transport: {summary}",
  "integrations.card.args": "Arguments: {args}",
  "integrations.card.cwd": "Working directory: {cwd}",
  "integrations.card.cwdDefault": "Server default",
  "integrations.card.auth": "Authentication: {summary}",
  "integrations.card.tokenUrl": "Token URL: {url}",
  "integrations.card.authorizationUrl": "Authorization URL: {url}",
  "integrations.card.secretStored": "Secret: saved",
  "integrations.card.secretUnset": "Secret: not set",
  "integrations.card.permissions": "Permissions: {summary}",
  "integrations.card.bundledNote":
    "Bundled MCPs are provided by default. Only the enabled state can be changed.",
  "integrations.card.oauthStartFallback": "Unable to start authentication.",
  "integrations.card.enabledLabel": "Enabled",
  "integrations.card.oauthStarting": "Starting authentication",
  "integrations.card.oauthStart": "Start authentication",
  "integrations.card.toolsHide": "Hide tools",
  "integrations.card.toolsShow": "View tools",
  "integrations.card.widgetsHide": "Hide widgets",
  "integrations.card.widgetsShow": "View widgets",
  "integrations.card.promptsHide": "Hide prompts",
  "integrations.card.promptsShow": "View prompts",
  "integrations.card.resourcesHide": "Hide resources",
  "integrations.card.resourcesShow": "View resources",
  "integrations.card.editClose": "Close editor",
  "integrations.card.editOpen": "Edit",
  "integrations.card.delete": "Delete",
  "integrations.card.toolsPanelLabel": "{label} tools",
  "integrations.card.toolsTitle": "Available tools",
  "integrations.card.toolsLoading": "Loading tools.",
  "integrations.card.toolsLoadError": "Unable to load tools.",
  "integrations.card.toolsEmptyEnabled":
    "No tools are available. Check the server connection and settings.",
  "integrations.card.toolsEmptyDisabled":
    "No tools are available. Enable the integration to use tools.",
  "integrations.card.widgetsPanelLabel": "{label} widgets",
  "integrations.card.widgetsTitle": "Available widgets",
  "integrations.card.widgetsLoading": "Loading widgets.",
  "integrations.card.widgetsLoadError": "Unable to load widgets.",
  "integrations.card.widgetsDisabled":
    "Disabled. Enable the integration to use widgets.",
  "integrations.card.widgetsEmpty": "No widgets are available.",
  "integrations.card.promptsPanelLabel": "{label} prompts",
  "integrations.card.promptsTitle": "Available prompts",
  "integrations.card.promptsLoading": "Loading prompts.",
  "integrations.card.promptsLoadError": "Unable to load prompts.",
  "integrations.card.promptsDisabled":
    "Disabled. Enable the integration to use prompts.",
  "integrations.card.promptsEmpty": "No prompts are available.",
  "integrations.card.resourcesPanelLabel": "{label} resources",
  "integrations.card.resourcesTitle": "Available resources",
  "integrations.card.resourcesLoading": "Loading resources.",
  "integrations.card.resourcesLoadError": "Unable to load resources.",
  "integrations.card.resourcesDisabled":
    "Disabled. Enable the integration to use resources.",
  "integrations.card.resourcesEmpty": "No resources are available.",
  "integrations.card.resourceTemplates": "Resource templates",

  "integrations.widget.modeTemplate": "Template",
  "integrations.widget.modeGuideline": "Guideline",
  "integrations.widget.originAuto": "Auto-generated",
  "integrations.widget.originMcp": "Provided by MCP",

  "integrations.prompt.arguments": "Arguments: {arguments}",

  "integrations.create.title": "Register new MCP",
  "integrations.create.closeAria": "Close register new MCP",
  "integrations.create.close": "Close",
  "integrations.create.label": "Name",
  "integrations.create.kind": "Kind",
  "integrations.create.endpoint": "Server address",
  "integrations.create.secretLabel": "Secret (token/password)",
  "integrations.create.secretPlaceholder":
    "Encrypted on the server (not shown after saving)",
  "integrations.create.command": "Command",
  "integrations.create.args": "Arguments (one per line)",
  "integrations.create.cwd": "Working directory",
  "integrations.create.cwdPlaceholder": "/srv/mcp (allowed path)",
  "integrations.create.enabled": "Enabled",
  "integrations.create.note":
    "Ready to use right after registration. Widget support is determined automatically.",
  "integrations.create.submit": "Register MCP",
  "integrations.create.submitting": "Saving",

  "integrations.edit.secretLabel":
    "New secret (leave blank to keep the current one)",
  "integrations.edit.secretPlaceholder": "Enter only when rotating the key",
  "integrations.edit.cwd":
    "Working directory (leave blank to keep the current one)",
  "integrations.edit.save": "Save changes",

  "integrations.auth.summary": "MCP HTTP authentication",
  "integrations.auth.method": "Authentication method",
  "integrations.auth.headerName": "Header name",
  "integrations.auth.queryParamName": "Query parameter name",
  "integrations.auth.flow": "Authorization flow",
  "integrations.auth.authorizationUrl": "Authorization URL",
  "integrations.auth.tokenUrl": "Token URL",
  "integrations.auth.clientId": "Client ID",
  "integrations.auth.scope": "Scope (optional)",
  "integrations.auth.clearStoredSecret": "Delete stored secret",
  "integrations.auth.note":
    "The secret is encrypted and stored on the server and is not shown again after saving.",
  "integrations.auth.noteOAuth2":
    "Leave OAuth2 fields blank and the server configures them automatically. The secret is encrypted and stored on the server and is not shown again after saving.",
};

export const integrationsCatalogs = {
  ko: integrationsKo,
  ja: integrationsJa,
  "zh-CN": integrationsZhCN,
  "zh-TW": integrationsZhTW,
  en: integrationsEn,
} as const;
