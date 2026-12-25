# Errors — Русский

`86` error keys. Canonical texts live in the code (`register_service_errors`); localized texts in `translations/errors.ru.json`.

| Код | Статус | Параметры | Действие | Текст |
|---|---|---|---|---|
| `error.400.already_workspace_member` | 400 | — | `fix_input` | Пользователь уже является участником этого рабочего пространства |
| `error.400.bad_request` | 400 | — | `fix_input` | Некорректный запрос |
| `error.400.captcha_invalid` | 400 | — | `retry` | Проверка капчи не пройдена. Пожалуйста, попробуйте ещё раз. |
| `error.400.captcha_required` | 400 | — | `retry` | Требуется токен капчи. |
| `error.400.display_name_emoji` | 400 | — | `fix_input` | Отображаемое имя не может содержать эмодзи |
| `error.400.display_name_forbidden_chars` | 400 | — | `fix_input` | Отображаемое имя содержит запрещённые символы |
| `error.400.display_name_invisible_chars` | 400 | — | `fix_input` | Отображаемое имя содержит невидимые символы |
| `error.400.display_name_too_short` | 400 | — | `fix_input` | Отображаемое имя должно содержать не менее 2 символов |
| `error.400.expected_account_invalid` | 400 | — | `bug` | Ожидаемый аккаунт указан в недопустимом формате |
| `error.400.expected_list` | 400 | — | `fix_input` | Ожидался список элементов |
| `error.400.field.blank` | 400 | `field` | `fix_input` | Поле «{field}» не может быть пустым |
| `error.400.field.does_not_exist` | 400 | `field` | `fix_input` | «{field}» не существует |
| `error.400.field.invalid` | 400 | `field` | `fix_input` | Поле «{field}» содержит недопустимое значение |
| `error.400.field.invalid_choice` | 400 | `field` | `fix_input` | Недопустимый вариант для поля «{field}» |
| `error.400.field.max_length` | 400 | `field`, `max_length` | `fix_input` | Поле «{field}» должно содержать не более {max_length} символов |
| `error.400.field.max_value` | 400 | `field`, `max_value` | `fix_input` | Значение поля «{field}» должно быть не больше {max_value} |
| `error.400.field.min_length` | 400 | `field`, `min_length` | `fix_input` | Поле «{field}» должно содержать не менее {min_length} символов |
| `error.400.field.min_value` | 400 | `field`, `min_value` | `fix_input` | Значение поля «{field}» должно быть не меньше {min_value} |
| `error.400.field.null` | 400 | `field` | `fix_input` | Поле «{field}» не может быть null |
| `error.400.field.required` | 400 | `field` | `fix_input` | Поле «{field}» обязательно |
| `error.400.field.unique` | 400 | `field` | `fix_input` | Значение поля «{field}» должно быть уникальным |
| `error.400.invalid_ad_id` | 400 | — | `fix_input` | Недопустимый идентификатор объявления |
| `error.400.invalid_invitation_phone` | 400 | — | `fix_input` | Это не международный номер телефона |
| `error.400.invalid_provision_username` | 400 | — | `fix_input` | Недопустимое имя пользователя для создаваемого аккаунта |
| `error.400.invalid_role` | 400 | — | `fix_input` | Недопустимая роль |
| `error.400.invitation_already_used` | 400 | — | `fix_input` | Приглашение уже было использовано |
| `error.400.invitation_declined` | 400 | — | `contact_support` | Приглашение было отклонено |
| `error.400.invitation_expired` | 400 | — | `contact_support` | Срок действия приглашения истёк |
| `error.400.invitation_revoked` | 400 | — | `contact_support` | Приглашение было отозвано |
| `error.400.payload_too_large` | 400 | `limit` | `fix_input` | Прикреплённые данные слишком велики (лимит {limit} байт) |
| `error.400.phone_invitations_disabled` | 400 | — | `fix_input` | Приглашения по номеру телефона здесь недоступны |
| `error.400.too_many_ids` | 400 | `requested`, `limit` | `fix_input` | Слишком много идентификаторов: запрошено {requested}, максимум {limit} за один запрос |
| `error.400.validation_error` | 400 | — | `fix_input` | Ошибка валидации |
| `error.400.verification_failed` | 400 | — | `verify` | Проверка не пройдена |
| `error.400.verification_invalid_factor` | 400 | — | `verify` | Этот способ подтверждения недоступен |
| `error.400.workspace_slug_taken` | 400 | — | `fix_input` | Slug рабочего пространства уже занят |
| `error.401.unauthorized` | 401 | — | `reauthenticate` | Требуется аутентификация |
| `error.402.entitlement_required` | 402 | — | `fix_input` | Тариф владельца рабочего пространства не включает эту возможность |
| `error.402.member_limit_reached` | 402 | `limit` | `fix_input` | Достигнут лимит участников рабочего пространства ({limit}) |
| `error.402.payment_required` | 402 | — | `retry` | Требуется оплата |
| `error.403.delegation_scope` | 403 | — | `bug` | Делегированный доступ не распространяется на этот запрос |
| `error.403.forbidden` | 403 | — | `retry` | У вас нет прав для выполнения этого действия |
| `error.403.forbidden_workspace` | 403 | — | `contact_support` | У вас нет доступа к этому рабочему пространству |
| `error.403.last_owner_cannot_be_removed` | 403 | — | `fix_input` | Нельзя удалить последнего владельца; сначала передайте права владения |
| `error.403.membership_suspended` | 403 | `reason` | `fix_input` | Ваше членство в этом рабочем пространстве приостановлено ({reason}) |
| `error.403.missing_capability` | 403 | `capability` | `contact_support` | Ваша роль не включает право {capability} в этом рабочем пространстве |
| `error.403.network_blocked` | 403 | — | `contact_support` | Запросы из этой сети не разрешены. |
| `error.403.role_exceeds_inviter_rank` | 403 | `role` | `fix_input` | Вы не можете выдать роль, которая превышает вашу собственную ({role}) |
| `error.403.verification_enrollment_required` | 403 | — | `verify` | Требуется регистрация фактора подтверждения. |
| `error.403.verification_required` | 403 | — | `verify` | Требуется дополнительная проверка |
| `error.403.workspace_creation_closed` | 403 | — | `contact_support` | На этом сервере вам недоступно создание рабочих пространств |
| `error.404.ad_not_found` | 404 | — | `retry` | Объявление не найдено |
| `error.404.invitation_not_found` | 404 | — | `fix_input` | Приглашение не найдено |
| `error.404.join_code_not_found` | 404 | — | `fix_input` | Нет рабочего пространства с таким кодом |
| `error.404.join_request_not_found` | 404 | — | `fix_input` | Заявка на вступление не найдена |
| `error.404.member_not_found` | 404 | — | `fix_input` | Участник не найден в этом рабочем пространстве |
| `error.404.not_found` | 404 | — | `retry` | Запрошенный ресурс не найден |
| `error.404.verification_challenge_not_found` | 404 | — | `verify` | Запрос на подтверждение не найден или истёк |
| `error.404.workspace_not_found` | 404 | — | `fix_input` | Рабочее пространство не найдено |
| `error.405.method_not_allowed` | 405 | — | `retry` | Метод не разрешён |
| `error.406.not_acceptable` | 406 | — | `retry` | Недопустимый формат ответа |
| `error.408.request_timeout` | 408 | — | `retry` | Время ожидания запроса истекло |
| `error.409.account_mismatch` | 409 | — | `reauthenticate` | Запрос отправлен от имени аккаунта, в который здесь не выполнен вход |
| `error.409.conflict` | 409 | — | `fix_input` | Ресурс уже существует |
| `error.409.email_already_registered` | 409 | — | `reauthenticate` | Аккаунт с этим email уже существует — войдите в него |
| `error.409.invitation_requires_phone_sign_in` | 409 | — | `reauthenticate` | Это приглашение отправлено на номер телефона — войдите с этим номером, чтобы принять его |
| `error.409.join_request_not_pending` | 409 | — | `fix_input` | По этой заявке уже принято решение, или она отозвана |
| `error.409.join_request_pending` | 409 | — | `fix_input` | У вас уже есть заявка на вступление, ожидающая решения |
| `error.409.workspace_is_instance_default` | 409 | — | `fix_input` | Это рабочее пространство по умолчанию для сервера, его нельзя удалить — сначала укажите другое |
| `error.409.workspace_is_personal` | 409 | — | `fix_input` | Личное рабочее пространство нельзя удалить на этом сервере — оно создаётся заново при следующем входе |
| `error.410.gone` | 410 | — | `retry` | Ресурс был безвозвратно удалён |
| `error.413.payload_too_large` | 413 | — | `retry` | Тело запроса слишком большое |
| `error.415.unsupported_media_type` | 415 | — | `retry` | Неподдерживаемый тип данных |
| `error.422.unprocessable_entity` | 422 | — | `wait_and_retry` | Невозможно обработать данные запроса |
| `error.423.locked` | 423 | — | `wait_and_retry` | Ресурс заблокирован |
| `error.423.verification_locked` | 423 | — | `wait_and_retry` | Слишком много неудачных попыток — подтверждение заблокировано |
| `error.429.invitation_grant_pending` | 429 | `retry_after` | `wait_and_retry` | Ссылка для входа по этому приглашению ещё действует; запросить новую можно через {retry_after} с |
| `error.429.invitation_resend_cooldown` | 429 | `retry_after` | `wait_and_retry` | Это приглашение недавно отправлялось; отправить снова можно через {retry_after} с |
| `error.429.rate_limit` | 429 | `retry_after_display`, `retry_after`, `retry_after_minutes` | `wait_and_retry` | Слишком много попыток. Повторите попытку через {retry_after_display} ({retry_after} с, около {retry_after_minutes} мин). |
| `error.429.too_many_requests` | 429 | — | `wait_and_retry` | Слишком много запросов. Пожалуйста, повторите попытку позже. |
| `error.500.internal` | 500 | — | `contact_support` | Что-то пошло не так |
| `error.503.auth_unavailable` | 503 | — | `wait_and_retry` | Сервис аутентификации недоступен; повторите попытку позже |
| `error.503.billing_unavailable` | 503 | — | `wait_and_retry` | Сервис биллинга недоступен; повторите попытку позже |
| `error.503.mandate_unavailable` | 503 | — | `retry` | Не удалось проверить доступ к рабочему пространству |
| `error.503.profiles_not_configured` | 503 | — | `contact_support` | В этой инсталляции не настроен сервис профилей — отображаемое имя здесь записать нельзя |
| `error.503.profiles_unavailable` | 503 | — | `wait_and_retry` | Сервис профилей недоступен; повторите попытку позже |
