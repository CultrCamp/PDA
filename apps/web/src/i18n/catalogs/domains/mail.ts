const mailKo = {
  "integrations.mail.mode.smtpImap": "SMTP+IMAP",
  "integrations.mail.mode.smtp": "SMTP만",
  "integrations.mail.mode.imap": "IMAP만",

  "integrations.mail.error.labelConflict": "같은 이름의 메일 계정이 이미 있습니다.",
  "integrations.mail.error.notFound": "요청한 메일 계정을 찾을 수 없습니다.",
  "integrations.mail.error.storageUnavailable":
    "메일 저장소에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.",
  "integrations.mail.error.authRequired": "로그인이 필요합니다. 다시 로그인해 주세요.",
  "integrations.mail.error.originDenied": "이 페이지에서 요청을 보낼 수 없습니다.",
  "integrations.mail.error.policyReadNotAllowed":
    "이 계정은 읽기가 꺼져 있어 조회·검색·읽음 처리를 할 수 없습니다.",
  "integrations.mail.error.policyWriteNotAllowed":
    "이 계정은 쓰기가 꺼져 있어 발송할 수 없습니다.",
  "integrations.mail.error.policyOperationNotAllowed":
    "이 작업은 메일 정책상 허용되지 않습니다.",
  "integrations.mail.error.modeNotSupported": "계정 모드에서 지원하지 않는 작업입니다.",
  "integrations.mail.error.accountDisabled": "비활성화된 메일 계정입니다.",
  "integrations.mail.error.recipientNotAllowed":
    "수신자가 메일 화이트리스트에 없어 발송할 수 없습니다.",
  "integrations.mail.error.allowlistEmpty":
    "수신자 화이트리스트가 비어 있어 발송할 수 없습니다.",
  "integrations.mail.error.credentialsMissing":
    "메일 자격 증명이 저장되지 않았습니다. 사용자 이름과 비밀번호를 입력해 주세요.",
  "integrations.mail.error.requestFailed": "메일 요청을 처리할 수 없습니다.",
  "integrations.mail.error.forbidden": "이 작업을 수행할 권한이 없습니다.",

  "integrations.mail.validation.portRequired": "포트를 입력해 주세요.",
  "integrations.mail.validation.portRange": "포트는 1~65535 범위의 정수여야 합니다.",
  "integrations.mail.validation.labelRequired": "이름을 입력해 주세요.",
  "integrations.mail.validation.labelTooLong": "이름은 64자 이하로 입력해 주세요.",
  "integrations.mail.validation.hostRequired": "호스트를 입력해 주세요.",

  "integrations.mail.account.credentialsSet": "자격 증명 저장됨",
  "integrations.mail.account.credentialsUnset": "자격 증명 미설정",
  "integrations.mail.account.tlsOn": "켜짐",
  "integrations.mail.account.tlsOff": "꺼짐",
  "integrations.mail.account.endpointLine":
    "{label}: {host} · 포트 {port} · TLS {tls} · {credentials}",
  "integrations.mail.account.readAllowed": "읽기 허용",
  "integrations.mail.account.readBlocked": "읽기 차단",
  "integrations.mail.account.writeAllowed": "쓰기 허용",
  "integrations.mail.account.writeBlocked": "쓰기 차단",
  "integrations.mail.account.edit": "수정",
  "integrations.mail.account.added": "{label} 메일 계정을 추가했습니다.",
  "integrations.mail.account.updated": "{label} 메일 계정을 수정했습니다.",
  "integrations.mail.account.enabledNotice": "{label} 메일 계정을 활성화했습니다.",
  "integrations.mail.account.disabledNotice": "{label} 메일 계정을 비활성화했습니다.",
  "integrations.mail.account.deleted": "{label} 메일 계정을 삭제했습니다.",
  "integrations.mail.account.allowlistAddressRequired": "이메일 주소를 입력해 주세요.",
  "integrations.mail.account.allowlistAdded": "화이트리스트에 주소를 추가했습니다.",
  "integrations.mail.account.allowlistRemoved": "화이트리스트에서 주소를 삭제했습니다.",
  "integrations.mail.account.authRequired": "인증이 필요합니다. {message}",
  "integrations.mail.account.offline":
    "오프라인 상태입니다. 마지막으로 불러온 목록을 표시합니다.",
  "integrations.mail.account.title": "메일 계정",
  "integrations.mail.account.addAria": "새 메일 계정 추가",
  "integrations.mail.account.loading": "메일 계정을 불러오는 중입니다.",
  "integrations.mail.account.empty":
    "등록된 메일 계정이 없습니다. + 버튼으로 메일 계정을 추가해 주세요.",
  "integrations.mail.account.allowlistEmpty":
    "화이트리스트가 비어 있어 메일을 보낼 수 없습니다.",
  "integrations.mail.account.allowlistRemoveAria": "{address} 삭제",
  "integrations.mail.account.add": "추가",
  "integrations.mail.account.editTitle": "메일 계정 수정",
  "integrations.mail.account.addTitle": "메일 계정 추가",
  "integrations.mail.account.passwordPlaceholder": "변경 시에만 입력",
  "integrations.mail.account.mode": "모드",
  "integrations.mail.account.read": "읽기",
  "integrations.mail.account.write": "쓰기",

  "integrations.mailMcp.label": "메일 MCP",
  "integrations.mailMcp.discoveryFailed":
    "통합은 저장되었지만 도구 발견을 완료하지 못했습니다",
  "integrations.mailMcp.summary": "메일 MCP 통합 {total}개 · 활성 {active}개",
  "integrations.mailMcp.addTitle": "메일 MCP 추가",
  "integrations.mailMcp.editTitle": "메일 MCP 수정",
  "integrations.mailMcp.loading": "메일 MCP 통합을 불러오는 중입니다.",
  "integrations.mailMcp.scopeLabel": "계정 범위",
  "integrations.mailMcp.scopeAll": "모든 메일 계정",
  "integrations.mailMcp.scopeSelected": "특정 메일 계정 선택",
  "integrations.mailMcp.accountsLabel": "메일 계정",
  "integrations.mailMcp.accountsEmpty": "등록된 메일 계정이 없습니다.",
  "integrations.mailMcp.validation.accountsRequired":
    "메일 계정을 하나 이상 선택해 주세요.",
  "integrations.mailMcp.error.integrationMissing":
    "요청한 메일 MCP 통합을 찾을 수 없습니다.",
  "integrations.mailMcp.error.executableUnavailable":
    "메일 MCP 실행 파일을 사용할 수 없습니다. 서버 설치 상태를 확인해 주세요.",
  "integrations.mailMcp.error.configUnavailable":
    "메일 MCP 설정 파일을 사용할 수 없습니다. 서버 설치 상태를 확인해 주세요.",
  "integrations.mailMcp.error.managedFieldsImmutable":
    "메일 MCP 통합의 실행 설정은 서버가 관리하므로 변경할 수 없습니다.",
  "integrations.mailMcp.error.notMailMcpIntegration":
    "메일 MCP 통합만 수정할 수 있습니다.",
  "integrations.mailMcp.error.storageUnavailable":
    "메일 MCP 저장소에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.",
  "integrations.mailMcp.error.requestFailed": "메일 MCP 요청을 처리할 수 없습니다.",
} as const;

export type MailMessageKey = keyof typeof mailKo;

const mailJa: Record<MailMessageKey, string> = {
  "integrations.mail.mode.smtpImap": "SMTP+IMAP",
  "integrations.mail.mode.smtp": "SMTP のみ",
  "integrations.mail.mode.imap": "IMAP のみ",

  "integrations.mail.error.labelConflict":
    "同じ名前のメールアカウントがすでにあります。",
  "integrations.mail.error.notFound":
    "要求されたメールアカウントが見つかりません。",
  "integrations.mail.error.storageUnavailable":
    "メールストレージに接続できません。しばらくしてから再度試してください。",
  "integrations.mail.error.authRequired":
    "ログインが必要です。再度ログインしてください。",
  "integrations.mail.error.originDenied":
    "このページからリクエストを送信できません。",
  "integrations.mail.error.policyReadNotAllowed":
    "このアカウントは読み取りが無効なため、参照・検索・既読処理を実行できません。",
  "integrations.mail.error.policyWriteNotAllowed":
    "このアカウントは書き込みが無効なため送信できません。",
  "integrations.mail.error.policyOperationNotAllowed":
    "この操作はメールポリシーで許可されていません。",
  "integrations.mail.error.modeNotSupported":
    "アカウントモードでサポートされていない操作です。",
  "integrations.mail.error.accountDisabled": "無効なメールアカウントです。",
  "integrations.mail.error.recipientNotAllowed":
    "受信者がメールホワイトリストにないため送信できません。",
  "integrations.mail.error.allowlistEmpty":
    "受信者ホワイトリストが空のため送信できません。",
  "integrations.mail.error.credentialsMissing":
    "メール認証情報が保存されていません。ユーザー名とパスワードを入力してください。",
  "integrations.mail.error.requestFailed": "メールリクエストを処理できません。",
  "integrations.mail.error.forbidden": "この操作を実行する権限がありません。",

  "integrations.mail.validation.portRequired": "ポートを入力してください。",
  "integrations.mail.validation.portRange":
    "ポートは 1～65535 の整数で入力してください。",
  "integrations.mail.validation.labelRequired": "名前を入力してください。",
  "integrations.mail.validation.labelTooLong":
    "名前は 64 文字以内で入力してください。",
  "integrations.mail.validation.hostRequired": "ホストを入力してください。",

  "integrations.mail.account.credentialsSet": "認証情報を保存済み",
  "integrations.mail.account.credentialsUnset": "認証情報未設定",
  "integrations.mail.account.tlsOn": "有効",
  "integrations.mail.account.tlsOff": "無効",
  "integrations.mail.account.endpointLine":
    "{label}: {host} · ポート {port} · TLS {tls} · {credentials}",
  "integrations.mail.account.readAllowed": "読み取り許可",
  "integrations.mail.account.readBlocked": "読み取りブロック",
  "integrations.mail.account.writeAllowed": "書き込み許可",
  "integrations.mail.account.writeBlocked": "書き込みブロック",
  "integrations.mail.account.edit": "編集",
  "integrations.mail.account.added":
    "{label} メールアカウントを追加しました。",
  "integrations.mail.account.updated":
    "{label} メールアカウントを更新しました。",
  "integrations.mail.account.enabledNotice":
    "{label} メールアカウントを有効にしました。",
  "integrations.mail.account.disabledNotice":
    "{label} メールアカウントを無効にしました。",
  "integrations.mail.account.deleted":
    "{label} メールアカウントを削除しました。",
  "integrations.mail.account.allowlistAddressRequired":
    "メールアドレスを入力してください。",
  "integrations.mail.account.allowlistAdded":
    "ホワイトリストにアドレスを追加しました。",
  "integrations.mail.account.allowlistRemoved":
    "ホワイトリストからアドレスを削除しました。",
  "integrations.mail.account.authRequired": "認証が必要です。{message}",
  "integrations.mail.account.offline":
    "オフラインです。最後に読み込んだ一覧を表示しています。",
  "integrations.mail.account.title": "メールアカウント",
  "integrations.mail.account.addAria": "新しいメールアカウントを追加",
  "integrations.mail.account.loading": "メールアカウントを読み込んでいます。",
  "integrations.mail.account.empty":
    "登録済みのメールアカウントはありません。+ ボタンからメールアカウントを追加してください。",
  "integrations.mail.account.allowlistEmpty":
    "ホワイトリストが空のためメールを送信できません。",
  "integrations.mail.account.allowlistRemoveAria": "{address} を削除",
  "integrations.mail.account.add": "追加",
  "integrations.mail.account.editTitle": "メールアカウントを編集",
  "integrations.mail.account.addTitle": "メールアカウントを追加",
  "integrations.mail.account.passwordPlaceholder": "変更時のみ入力",
  "integrations.mail.account.mode": "モード",
  "integrations.mail.account.read": "読み取り",
  "integrations.mail.account.write": "書き込み",

  "integrations.mailMcp.label": "メール MCP",
  "integrations.mailMcp.discoveryFailed":
    "統合は保存されましたが、ツール検出を完了できませんでした",
  "integrations.mailMcp.summary":
    "メール MCP 統合 {total} 件 · 有効 {active} 件",
  "integrations.mailMcp.addTitle": "メール MCP を追加",
  "integrations.mailMcp.editTitle": "メール MCP を編集",
  "integrations.mailMcp.loading": "メール MCP 統合を読み込んでいます。",
  "integrations.mailMcp.scopeLabel": "アカウント範囲",
  "integrations.mailMcp.scopeAll": "すべてのメールアカウント",
  "integrations.mailMcp.scopeSelected": "特定のメールアカウントを選択",
  "integrations.mailMcp.accountsLabel": "メールアカウント",
  "integrations.mailMcp.accountsEmpty":
    "登録済みのメールアカウントはありません。",
  "integrations.mailMcp.validation.accountsRequired":
    "メールアカウントを 1 つ以上選択してください。",
  "integrations.mailMcp.error.integrationMissing":
    "要求されたメール MCP 統合が見つかりません。",
  "integrations.mailMcp.error.executableUnavailable":
    "メール MCP の実行ファイルを使用できません。サーバーのインストール状態を確認してください。",
  "integrations.mailMcp.error.configUnavailable":
    "メール MCP の設定ファイルを使用できません。サーバーのインストール状態を確認してください。",
  "integrations.mailMcp.error.managedFieldsImmutable":
    "メール MCP 統合の実行設定はサーバーが管理するため変更できません。",
  "integrations.mailMcp.error.notMailMcpIntegration":
    "メール MCP 統合のみ編集できます。",
  "integrations.mailMcp.error.storageUnavailable":
    "メール MCP ストレージに接続できません。しばらくしてから再度試してください。",
  "integrations.mailMcp.error.requestFailed":
    "メール MCP リクエストを処理できません。",
};

const mailZhCN: Record<MailMessageKey, string> = {
  "integrations.mail.mode.smtpImap": "SMTP+IMAP",
  "integrations.mail.mode.smtp": "仅 SMTP",
  "integrations.mail.mode.imap": "仅 IMAP",

  "integrations.mail.error.labelConflict": "已存在同名邮件账户。",
  "integrations.mail.error.notFound": "找不到请求的邮件账户。",
  "integrations.mail.error.storageUnavailable": "无法连接邮件存储。请稍后重试。",
  "integrations.mail.error.authRequired": "需要登录。请重新登录。",
  "integrations.mail.error.originDenied": "无法从此页面发送请求。",
  "integrations.mail.error.policyReadNotAllowed":
    "此账户已关闭读取，无法执行查看、搜索和标记已读。",
  "integrations.mail.error.policyWriteNotAllowed":
    "此账户已关闭写入，无法发送邮件。",
  "integrations.mail.error.policyOperationNotAllowed":
    "此操作不被邮件策略允许。",
  "integrations.mail.error.modeNotSupported": "账户模式不支持此操作。",
  "integrations.mail.error.accountDisabled": "邮件账户已禁用。",
  "integrations.mail.error.recipientNotAllowed":
    "收件人不在邮件白名单中，无法发送。",
  "integrations.mail.error.allowlistEmpty": "收件人白名单为空，无法发送。",
  "integrations.mail.error.credentialsMissing":
    "未保存邮件凭据。请输入用户名和密码。",
  "integrations.mail.error.requestFailed": "无法处理邮件请求。",
  "integrations.mail.error.forbidden": "没有执行此操作的权限。",

  "integrations.mail.validation.portRequired": "请输入端口。",
  "integrations.mail.validation.portRange":
    "端口必须是 1~65535 范围内的整数。",
  "integrations.mail.validation.labelRequired": "请输入名称。",
  "integrations.mail.validation.labelTooLong": "名称最多输入 64 个字符。",
  "integrations.mail.validation.hostRequired": "请输入主机。",

  "integrations.mail.account.credentialsSet": "凭据已保存",
  "integrations.mail.account.credentialsUnset": "凭据未设置",
  "integrations.mail.account.tlsOn": "开启",
  "integrations.mail.account.tlsOff": "关闭",
  "integrations.mail.account.endpointLine":
    "{label}: {host} · 端口 {port} · TLS {tls} · {credentials}",
  "integrations.mail.account.readAllowed": "允许读取",
  "integrations.mail.account.readBlocked": "禁止读取",
  "integrations.mail.account.writeAllowed": "允许写入",
  "integrations.mail.account.writeBlocked": "禁止写入",
  "integrations.mail.account.edit": "编辑",
  "integrations.mail.account.added": "已添加 {label} 邮件账户。",
  "integrations.mail.account.updated": "已更新 {label} 邮件账户。",
  "integrations.mail.account.enabledNotice": "已启用 {label} 邮件账户。",
  "integrations.mail.account.disabledNotice": "已禁用 {label} 邮件账户。",
  "integrations.mail.account.deleted": "已删除 {label} 邮件账户。",
  "integrations.mail.account.allowlistAddressRequired": "请输入邮箱地址。",
  "integrations.mail.account.allowlistAdded": "已将地址添加到白名单。",
  "integrations.mail.account.allowlistRemoved": "已从白名单删除地址。",
  "integrations.mail.account.authRequired": "需要认证。{message}",
  "integrations.mail.account.offline":
    "当前处于离线状态。正在显示上次加载的列表。",
  "integrations.mail.account.title": "邮件账户",
  "integrations.mail.account.addAria": "添加新邮件账户",
  "integrations.mail.account.loading": "正在加载邮件账户。",
  "integrations.mail.account.empty":
    "没有已注册的邮件账户。请使用 + 按钮添加邮件账户。",
  "integrations.mail.account.allowlistEmpty": "白名单为空，无法发送邮件。",
  "integrations.mail.account.allowlistRemoveAria": "删除 {address}",
  "integrations.mail.account.add": "添加",
  "integrations.mail.account.editTitle": "编辑邮件账户",
  "integrations.mail.account.addTitle": "添加邮件账户",
  "integrations.mail.account.passwordPlaceholder": "仅在更改时输入",
  "integrations.mail.account.mode": "模式",
  "integrations.mail.account.read": "读取",
  "integrations.mail.account.write": "写入",

  "integrations.mailMcp.label": "邮件 MCP",
  "integrations.mailMcp.discoveryFailed": "集成已保存，但未能完成工具发现",
  "integrations.mailMcp.summary": "邮件 MCP 集成 {total} 个 · 启用 {active} 个",
  "integrations.mailMcp.addTitle": "添加邮件 MCP",
  "integrations.mailMcp.editTitle": "编辑邮件 MCP",
  "integrations.mailMcp.loading": "正在加载邮件 MCP 集成。",
  "integrations.mailMcp.scopeLabel": "账户范围",
  "integrations.mailMcp.scopeAll": "所有邮件账户",
  "integrations.mailMcp.scopeSelected": "选择特定邮件账户",
  "integrations.mailMcp.accountsLabel": "邮件账户",
  "integrations.mailMcp.accountsEmpty": "没有已注册的邮件账户。",
  "integrations.mailMcp.validation.accountsRequired":
    "请至少选择一个邮件账户。",
  "integrations.mailMcp.error.integrationMissing":
    "找不到请求的邮件 MCP 集成。",
  "integrations.mailMcp.error.executableUnavailable":
    "无法使用邮件 MCP 可执行文件。请检查服务器安装状态。",
  "integrations.mailMcp.error.configUnavailable":
    "无法使用邮件 MCP 配置文件。请检查服务器安装状态。",
  "integrations.mailMcp.error.managedFieldsImmutable":
    "邮件 MCP 集成的执行设置由服务器管理，无法更改。",
  "integrations.mailMcp.error.notMailMcpIntegration":
    "只能修改邮件 MCP 集成。",
  "integrations.mailMcp.error.storageUnavailable":
    "无法连接邮件 MCP 存储。请稍后重试。",
  "integrations.mailMcp.error.requestFailed": "无法处理邮件 MCP 请求。",
};

const mailZhTW: Record<MailMessageKey, string> = {
  "integrations.mail.mode.smtpImap": "SMTP+IMAP",
  "integrations.mail.mode.smtp": "僅 SMTP",
  "integrations.mail.mode.imap": "僅 IMAP",

  "integrations.mail.error.labelConflict": "已存在同名郵件帳戶。",
  "integrations.mail.error.notFound": "找不到要求的郵件帳戶。",
  "integrations.mail.error.storageUnavailable": "無法連線到郵件儲存區。請稍後再試。",
  "integrations.mail.error.authRequired": "需要登入。請重新登入。",
  "integrations.mail.error.originDenied": "無法從此頁面傳送要求。",
  "integrations.mail.error.policyReadNotAllowed":
    "此帳戶已關閉讀取，無法執行檢視、搜尋與標記已讀。",
  "integrations.mail.error.policyWriteNotAllowed":
    "此帳戶已關閉寫入，無法傳送郵件。",
  "integrations.mail.error.policyOperationNotAllowed":
    "此操作不被郵件原則允許。",
  "integrations.mail.error.modeNotSupported": "帳戶模式不支援此操作。",
  "integrations.mail.error.accountDisabled": "郵件帳戶已停用。",
  "integrations.mail.error.recipientNotAllowed":
    "收件者不在郵件白名單中，無法傳送。",
  "integrations.mail.error.allowlistEmpty": "收件者白名單為空，無法傳送。",
  "integrations.mail.error.credentialsMissing":
    "未儲存郵件憑證。請輸入使用者名稱與密碼。",
  "integrations.mail.error.requestFailed": "無法處理郵件要求。",
  "integrations.mail.error.forbidden": "沒有執行此操作的權限。",

  "integrations.mail.validation.portRequired": "請輸入連接埠。",
  "integrations.mail.validation.portRange":
    "連接埠必須是 1~65535 範圍內的整數。",
  "integrations.mail.validation.labelRequired": "請輸入名稱。",
  "integrations.mail.validation.labelTooLong": "名稱最多輸入 64 個字元。",
  "integrations.mail.validation.hostRequired": "請輸入主機。",

  "integrations.mail.account.credentialsSet": "憑證已儲存",
  "integrations.mail.account.credentialsUnset": "憑證未設定",
  "integrations.mail.account.tlsOn": "開啟",
  "integrations.mail.account.tlsOff": "關閉",
  "integrations.mail.account.endpointLine":
    "{label}: {host} · 連接埠 {port} · TLS {tls} · {credentials}",
  "integrations.mail.account.readAllowed": "允許讀取",
  "integrations.mail.account.readBlocked": "封鎖讀取",
  "integrations.mail.account.writeAllowed": "允許寫入",
  "integrations.mail.account.writeBlocked": "封鎖寫入",
  "integrations.mail.account.edit": "編輯",
  "integrations.mail.account.added": "已新增 {label} 郵件帳戶。",
  "integrations.mail.account.updated": "已更新 {label} 郵件帳戶。",
  "integrations.mail.account.enabledNotice": "已啟用 {label} 郵件帳戶。",
  "integrations.mail.account.disabledNotice": "已停用 {label} 郵件帳戶。",
  "integrations.mail.account.deleted": "已刪除 {label} 郵件帳戶。",
  "integrations.mail.account.allowlistAddressRequired": "請輸入電子郵件地址。",
  "integrations.mail.account.allowlistAdded": "已將地址新增至白名單。",
  "integrations.mail.account.allowlistRemoved": "已從白名單刪除地址。",
  "integrations.mail.account.authRequired": "需要驗證。{message}",
  "integrations.mail.account.offline":
    "目前處於離線狀態。正在顯示上次載入的清單。",
  "integrations.mail.account.title": "郵件帳戶",
  "integrations.mail.account.addAria": "新增郵件帳戶",
  "integrations.mail.account.loading": "正在載入郵件帳戶。",
  "integrations.mail.account.empty":
    "沒有已註冊的郵件帳戶。請使用 + 按鈕新增郵件帳戶。",
  "integrations.mail.account.allowlistEmpty": "白名單為空，無法傳送郵件。",
  "integrations.mail.account.allowlistRemoveAria": "刪除 {address}",
  "integrations.mail.account.add": "新增",
  "integrations.mail.account.editTitle": "編輯郵件帳戶",
  "integrations.mail.account.addTitle": "新增郵件帳戶",
  "integrations.mail.account.passwordPlaceholder": "僅在變更時輸入",
  "integrations.mail.account.mode": "模式",
  "integrations.mail.account.read": "讀取",
  "integrations.mail.account.write": "寫入",

  "integrations.mailMcp.label": "郵件 MCP",
  "integrations.mailMcp.discoveryFailed": "整合已儲存，但未能完成工具探索",
  "integrations.mailMcp.summary": "郵件 MCP 整合 {total} 個 · 啟用 {active} 個",
  "integrations.mailMcp.addTitle": "新增郵件 MCP",
  "integrations.mailMcp.editTitle": "編輯郵件 MCP",
  "integrations.mailMcp.loading": "正在載入郵件 MCP 整合。",
  "integrations.mailMcp.scopeLabel": "帳戶範圍",
  "integrations.mailMcp.scopeAll": "所有郵件帳戶",
  "integrations.mailMcp.scopeSelected": "選擇特定郵件帳戶",
  "integrations.mailMcp.accountsLabel": "郵件帳戶",
  "integrations.mailMcp.accountsEmpty": "沒有已註冊的郵件帳戶。",
  "integrations.mailMcp.validation.accountsRequired": "請至少選擇一個郵件帳戶。",
  "integrations.mailMcp.error.integrationMissing":
    "找不到要求的郵件 MCP 整合。",
  "integrations.mailMcp.error.executableUnavailable":
    "無法使用郵件 MCP 執行檔。請檢查伺服器安裝狀態。",
  "integrations.mailMcp.error.configUnavailable":
    "無法使用郵件 MCP 設定檔。請檢查伺服器安裝狀態。",
  "integrations.mailMcp.error.managedFieldsImmutable":
    "郵件 MCP 整合的執行設定由伺服器管理，無法變更。",
  "integrations.mailMcp.error.notMailMcpIntegration":
    "只能修改郵件 MCP 整合。",
  "integrations.mailMcp.error.storageUnavailable":
    "無法連線到郵件 MCP 儲存區。請稍後再試。",
  "integrations.mailMcp.error.requestFailed": "無法處理郵件 MCP 要求。",
};

const mailEn: Record<MailMessageKey, string> = {
  "integrations.mail.mode.smtpImap": "SMTP+IMAP",
  "integrations.mail.mode.smtp": "SMTP only",
  "integrations.mail.mode.imap": "IMAP only",

  "integrations.mail.error.labelConflict":
    "A mail account with this name already exists.",
  "integrations.mail.error.notFound": "The requested mail account was not found.",
  "integrations.mail.error.storageUnavailable":
    "Unable to connect to mail storage. Please try again shortly.",
  "integrations.mail.error.authRequired":
    "Sign-in is required. Please sign in again.",
  "integrations.mail.error.originDenied":
    "Requests cannot be sent from this page.",
  "integrations.mail.error.policyReadNotAllowed":
    "Reading is disabled for this account, so view, search and mark-as-read are unavailable.",
  "integrations.mail.error.policyWriteNotAllowed":
    "Writing is disabled for this account, so mail cannot be sent.",
  "integrations.mail.error.policyOperationNotAllowed":
    "This operation is not allowed by the mail policy.",
  "integrations.mail.error.modeNotSupported":
    "This operation is not supported by the account mode.",
  "integrations.mail.error.accountDisabled": "This mail account is disabled.",
  "integrations.mail.error.recipientNotAllowed":
    "The recipient is not in the mail allowlist, so mail cannot be sent.",
  "integrations.mail.error.allowlistEmpty":
    "The recipient allowlist is empty, so mail cannot be sent.",
  "integrations.mail.error.credentialsMissing":
    "Mail credentials are not saved. Enter the username and password.",
  "integrations.mail.error.requestFailed": "Unable to process the mail request.",
  "integrations.mail.error.forbidden":
    "You do not have permission to perform this operation.",

  "integrations.mail.validation.portRequired": "Enter a port.",
  "integrations.mail.validation.portRange":
    "The port must be an integer between 1 and 65535.",
  "integrations.mail.validation.labelRequired": "Enter a name.",
  "integrations.mail.validation.labelTooLong":
    "The name must be 64 characters or fewer.",
  "integrations.mail.validation.hostRequired": "Enter a host.",

  "integrations.mail.account.credentialsSet": "Credentials saved",
  "integrations.mail.account.credentialsUnset": "Credentials not set",
  "integrations.mail.account.tlsOn": "on",
  "integrations.mail.account.tlsOff": "off",
  "integrations.mail.account.endpointLine":
    "{label}: {host} · Port {port} · TLS {tls} · {credentials}",
  "integrations.mail.account.readAllowed": "Read allowed",
  "integrations.mail.account.readBlocked": "Read blocked",
  "integrations.mail.account.writeAllowed": "Write allowed",
  "integrations.mail.account.writeBlocked": "Write blocked",
  "integrations.mail.account.edit": "Edit",
  "integrations.mail.account.added": "Added the {label} mail account.",
  "integrations.mail.account.updated": "Updated the {label} mail account.",
  "integrations.mail.account.enabledNotice": "Enabled the {label} mail account.",
  "integrations.mail.account.disabledNotice": "Disabled the {label} mail account.",
  "integrations.mail.account.deleted": "Deleted the {label} mail account.",
  "integrations.mail.account.allowlistAddressRequired": "Enter an email address.",
  "integrations.mail.account.allowlistAdded": "Added the address to the allowlist.",
  "integrations.mail.account.allowlistRemoved":
    "Removed the address from the allowlist.",
  "integrations.mail.account.authRequired": "Authentication required. {message}",
  "integrations.mail.account.offline": "You are offline. Showing the last loaded list.",
  "integrations.mail.account.title": "Mail accounts",
  "integrations.mail.account.addAria": "Add a new mail account",
  "integrations.mail.account.loading": "Loading mail accounts.",
  "integrations.mail.account.empty":
    "No mail accounts are registered. Use the + button to add a mail account.",
  "integrations.mail.account.allowlistEmpty":
    "The allowlist is empty, so mail cannot be sent.",
  "integrations.mail.account.allowlistRemoveAria": "Delete {address}",
  "integrations.mail.account.add": "Add",
  "integrations.mail.account.editTitle": "Edit mail account",
  "integrations.mail.account.addTitle": "Add mail account",
  "integrations.mail.account.passwordPlaceholder": "Enter only when changing",
  "integrations.mail.account.mode": "Mode",
  "integrations.mail.account.read": "Read",
  "integrations.mail.account.write": "Write",

  "integrations.mailMcp.label": "Mail MCP",
  "integrations.mailMcp.discoveryFailed":
    "The integration was saved, but tool discovery did not complete",
  "integrations.mailMcp.summary": "Mail MCP integrations: {total} · Active: {active}",
  "integrations.mailMcp.addTitle": "Add mail MCP",
  "integrations.mailMcp.editTitle": "Edit mail MCP",
  "integrations.mailMcp.loading": "Loading mail MCP integrations.",
  "integrations.mailMcp.scopeLabel": "Account scope",
  "integrations.mailMcp.scopeAll": "All mail accounts",
  "integrations.mailMcp.scopeSelected": "Select specific mail accounts",
  "integrations.mailMcp.accountsLabel": "Mail accounts",
  "integrations.mailMcp.accountsEmpty": "No mail accounts are registered.",
  "integrations.mailMcp.validation.accountsRequired":
    "Select at least one mail account.",
  "integrations.mailMcp.error.integrationMissing":
    "The requested mail MCP integration was not found.",
  "integrations.mailMcp.error.executableUnavailable":
    "The mail MCP executable is unavailable. Check the server installation.",
  "integrations.mailMcp.error.configUnavailable":
    "The mail MCP configuration file is unavailable. Check the server installation.",
  "integrations.mailMcp.error.managedFieldsImmutable":
    "The mail MCP integration execution settings are managed by the server and cannot be changed.",
  "integrations.mailMcp.error.notMailMcpIntegration":
    "Only mail MCP integrations can be edited.",
  "integrations.mailMcp.error.storageUnavailable":
    "Unable to connect to mail MCP storage. Please try again shortly.",
  "integrations.mailMcp.error.requestFailed":
    "Unable to process the mail MCP request.",
};

export const mailCatalogs = {
  ko: mailKo,
  ja: mailJa,
  "zh-CN": mailZhCN,
  "zh-TW": mailZhTW,
  en: mailEn,
} as const;
