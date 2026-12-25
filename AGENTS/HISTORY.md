# History

Newest first. Each entry ≤5 lines using the format defined in `AGENTS.md`.

---

## 2026-12-26 · вид консоли: светлая тема, значки задач, короткие пояснения
- What: цвета парами в `tokens.css` и переключатель темы; задачи значками; отчёт синхронизации под кнопкой; форма подключения в окне; редкие настройки модели свёрнуты; пояснения сокращены.
- Why: владелец попросил сделать консоль красивее и удобнее: поля вылезали из карточек, ответ синхронизации терялся под таблицей.
- Files: router_mcp/web/{templates,static}, web/{capabilities,invites}.py, tests/js/run-pages.mjs, AGENTS/SPEC.md
- Fixes-on-the-fly: `hidden` проигрывал `display`, и на «Моделях» всегда висели панель выделения и «Отменить»; статус в журнале стоял вне ячейки; открытая карточка модели сужала таблицу до её поставщика.
- Next: обновить установки и посмотреть на живых данных.

## 2026-12-25 · «Глубина рассуждения», зерно и формат ответа на «Прогоне»
- What: у подключений `openai-compat` форма показывает `reasoning_effort` (с `none`), `seed` и `response_format`; пустое поле не отправляется, действует карточка модели.
- Why: владелец искал в консоли, где задать `reasoning_effort` моделям `aisearch`; API эти поля уже принимал.
- Files: router_mcp/{adapters/openai_compat.py,web/capabilities.py}, tests/test_capabilities.py, AGENTS/SPEC.md
- Next: посмотреть форму в браузере.

## 2026-12-25 · третья модель `aisearch`: `qwen3.8-rvn:27b`
- What: на второй установке взята в реестр с `reasoning_effort: none` и контекстом 32768; ответила через роутер, 32638 токенов прошли, запрос чуть длиннее окна сервер отклонил с 400.
- Why: владелец хочет иметь возможность на неё переключиться.
- Files: AGENTS/STATE.md
- Next: проектам не выдана, выдаёт владелец.

## 2026-12-25 · контекст 16384 у двух моделей `ollama-mm24`
- What: `context_length` 16384 у `gemma4:12b-it-qat` и `qwen3.5:9b-q4_K_M`; `/api/ps` после запроса к первой показал 16384 и выгрузку через 30 минут, в журнале Ollama предел в одну модель. Служба Ollama не менялась.
- Why: владелец: сверх окна Ollama молча отбрасывает текст.
- Files: AGENTS/STATE.md

## 2026-12-25 · двум моделям `aisearch` вписан контекст 32768
- What: вторая установка обновлена владельцем до `5f6cc6e`; у `qwen3.8:27b` и `gemma4:31b-it-qat` `context_length` 32768, реестр перечитан, остальные поля прежние.
- Why: это настоящее окно запущенного сервера (владелец), а не 262144 из описания моделей.
- Files: AGENTS/STATE.md

## 2026-12-25 · размер контекста задаётся на карточке модели
- What: `PATCH /registry/models/…` принимает `context_length`, у моделей `openai-compat` появилось поле «Контекст».
- Why: Ollama размер не сообщает, а длинный запрос может обрезать без ошибки; проекту маскирования нужен настоящий предел.
- Files: router_mcp/web/api.py, router_mcp/web/static/js/pages/models.js, tests/test_registry_patch.py, AGENTS/SPEC.md
- Next: обновить вторую установку и вписать 32768 двум моделям `aisearch`.

## 2026-12-25 · замечания агента, который получал доступ
- What: приглашение можно ждать запросом `?wait`, проект сам меняет свой токен, `/project` говорит о журнале, контексте и очереди; токен в ответе выдачи один раз; пути, сеть и сбои описаны в `connect` и `/llms.txt`.
- Why: владелец передал отзыв агента о пути от ссылки до первого ответа модели.
- Files: router_mcp/{projects/invites.py,projects/service.py,storage/projects.py,web/invites.py,web/api.py,web/discovery.py}, tests/{test_invites,test_projects}.py, AGENTS/SPEC.md (59)
- Next: обновить установки, задать `INVITE_DECISION_USUALLY`, проверить `?wait` через nginx.

## 2026-12-25 · короткие имена моделей Yandex AI Studio
- What: `gpt://<каталог>/` и `emb://<каталог>/` убраны из имён моделей; полный адрес хранится в `upstream_id` и подставляется при отправке, старые строки переименует миграция.
- Why: владелец попросил скрыть; идентификатор каталога одинаков у всех моделей и виден проектам.
- Files: router_mcp/{registry/models.py,registry/service.py,adapters/openai_compat.py,storage/database.py,web/api.py,web/openai_api.py}, tests/test_short_model_ids.py, AGENTS/SPEC.md (58)
- Next: обновить вторую установку и отправить запрос одной модели `yandex-ai`.

## 2026-12-23 · три периметра: локальный, внешний национальный, внешний зарубежный
- What: у подключения и у проекта периметр `internal` | `national` | `foreign`; граница проекта включает всё, что ближе; анкета приглашения спрашивает то же. Старые `external` и `perimeter_only` понимаются.
- Why: владелец; данным можно выйти из сети и нельзя из страны, а признак был один.
- Files: router_mcp/{domain/perimeter.py,storage/*,projects/*,routing/router.py,web/*}, tests/test_perimeter.py, AGENTS/SPEC.md (44, 57)
- Next: решить границы проектов (личный сервер владелец обновил 2026-12-23).

## 2026-12-23 · надпись о каталоге: дело в подключении, а не в поставщике
- What: «Модели» и проверка здоровья говорят, что подключение не умеет запрашивать список; три сервиса Яндекса записаны в отложенные.
- Why: у `yandex` каталога якобы не было, а Yandex AI Studio его отдаёт (владелец спросил).
- Files: router_mcp/web/static/js/pages/models.js, router_mcp/web/health.py, AGENTS/STATE.md
- Next: цены моделей `yandex-ai`.

## 2026-12-23 · волна G: помесячная оплата делится между проектами
- What: платёж за подключение (сумма, валюта, доля роутера, основа деления, месяцы), запросы к нему с `cost_source = 'rent'`, автоматическое закрытие месяца, раздел «Помесячная оплата» на «Расходе», API `/rent`.
- Why: последняя волна ADR-0011; владелец предложил начать с подписки `codex-oauth`.
- Files: router_mcp/{accounting/rent.py,storage/rent.py,accounting/cost.py,routing/router.py,web/api.py,app.py}, router_mcp/web/static/js/components/rent.js, router_mcp/web/templates/spend.html, tests/test_rent.py
- Next: выкладка, сумма подписки от владельца, первое закрытие 1 января.

## 2026-12-23 · списание BotHub за картинки учитывается
- What: `openai-compat` просит `bothub.include_usage` и для картинок, caps идут в стоимость и в лимит; `gpt-image-2` и `gpt-image-1-mini` проверены живьём через `/v1/images`.
- Why: без цены в реестре картинка BotHub проходила мимо лимита проекта.
- Files: router_mcp/adapters/openai_compat.py, router_mcp/routing/router.py, tests/test_caps_debit.py, AGENTS/{SPEC,STATE}.md
- Next: волна G, нужна доля аренды от владельца.

## 2026-12-23 · картинки на /v1: generations и edits
- What: `POST /v1/images/generations` и `/v1/images/edits` поверх задач `text-to-image` и `image-to-image`; `response_format` отдаёт сам роутер (в ответе или подписанной ссылкой); тип картинки читается по байтам; `openai-compat` передаёт остальные параметры картинок OpenAI.
- Why: владелец вернулся к отложенному; клиентам OpenAI не хватало входа.
- Files: router_mcp/{web/openai_api.py,web/api.py,adapters/openai_compat.py,domain/pictures.py}, router_mcp/web/static/js/pages/projects.js, tests/test_openai_images.py, docs/adr/0013-openai-shaped-door.md
- Next: выкладка, проверка `gpt-image-2` и картинки BotHub; затем волна G.

## 2026-12-23 · эмбеддинги BotHub проверены на живом роутере
- What: три модели ответили, списание в caps сошлось с ценами сайта; `voyage` добавлен в распознавание по имени.
- Why: владелец обновил установку и прислал список эмбеддингов с сайта BotHub; vLLM пока не трогать.
- Files: router_mcp/adapters/openai_compat.py, tests/test_embeddings.py, AGENTS/{SPEC,STATE}.md
- Next: локальная `bge-m3` остаётся снятой (владелец); дальше картинки на `/v1` или волна G.

## 2026-12-23 · эмбеддинги: POST /v1/embeddings
- What: задача `text-to-embeddings` у подключений `openai-compat` и вход в формате OpenAI; подмены модели нет, векторы в журнал не пишутся; модель узнаётся по имени, задачи строки можно задать на карточке (`tasks`, `tasks_by_hand`), синхронизация их не трогает.
- Why: владелец выбрал эмбеддинги следующим шагом.
- Files: router_mcp/{adapters/openai_compat.py,web/openai_api.py,routing/router.py,web/api.py,domain/task.py}, router_mcp/web/static/js/pages/{models,projects}.js, tests/test_embeddings.py, docs/adr/0013-openai-shaped-door.md
- Next: выкладка на обе установки, запрос к BotHub, затем картинки на `/v1` или волна G.

## 2026-12-23 · волны E и F на обеих установках, пробная заявка пройдена
- What: владелец одобрил заявку №1, письма дошли; `gemma4:12b-it-qat` отвечает проекту `invite-check` по `/v1`. Личный сервер обновил владелец.
- Why: завершение выкладки; ожидание 30 с у Ollama владелец пока оставил.
- Files: AGENTS/{STATE,HISTORY}.md
- Next: волна G, перед ней напомнить про эмбеддинги и картинки.

## 2026-12-23 · вторая установка: предел 1 у Ollama и пробная заявка
- What: `max_concurrency` 1 у `ollama-mm24` и `ollama-aichat`; из трёх одновременных запросов прошли два по очереди, третий получил `provider_busy` через 30 с. Заявка №1 от `invite-check`: письма проекту и администратору приняты почтовым сервером.
- Why: просьба владельца.
- Files: AGENTS/{STATE,HISTORY}.md
- Next: решение владельца по заявке; ожидание 120 с, если согласится.

## 2026-12-23 · волны E и F стоят на второй установке
- What: обновлена из консоли до `2a69bb8` (статус `ok`, до того `6f7796d`); новые таблицы есть, `/requests` и остальные экраны отвечают 200, токен проекта видит только свои заявки. При запуске само ушло письмо о сроке `invite-check`, почтовый сервер его принял.
- Why: владелец согласился на выкладку.
- Files: AGENTS/{STATE,HISTORY}.md
- Next: предел 1 для серверов Ollama, пробная заявка с письмом, личный сервер.

## 2026-12-23 · волна F: хозяин сервера идёт первым
- What: у подключения `openai-compat` четыре настройки: предел одновременных запросов, ожидание в очереди, проба загрузки vLLM (`/metrics`), приоритет в запросе. Не дождавшийся получает `provider_busy` (503, `Retry-After`), подмена идёт только к другому поставщику. Столбец «Нагрузка» в «Подключениях».
- Why: просьба владельца; роутер на чужих серверах гость. Поле `priority` у vLLM подтверждено документацией, без `--scheduling-policy priority` оно даёт ошибку.
- Files: router_mcp/routing/{queue.py,router.py}, router_mcp/{providers.py,adapters/openai_compat.py,storage/database.py}, router_mcp/web/static/js/pages/connections.js, tests/test_provider_queue.py
- Next: выкладка волн E и F на обе установки; предел 1 для серверов Ollama; затем волна G.

## 2026-12-23 · волна E: заявки проектов и письма
- What: проект своим токеном просит модели, лимит или задаёт вопрос (пять инструментов MCP и `/api/v1/project/requests`); экран «Заявки» со счётчиком в меню; решение и выдача пишутся одной транзакцией; правки на карточке попадают в «Историю изменений». Письма заявителю (ответ, решение) и проекту (заявки, токены, конец срока за неделю).
- Why: просьба владельца сделать волны E и F; эмбеддинги и картинки он отложил, записаны в `STATE.md`, «Deferred».
- Files: router_mcp/{storage/requests.py,projects/requests.py,projects/letters.py,web/requests.py}, router_mcp/web/static/js/pages/requests.js, router_mcp/{mcp_server/tools.py,notify/service.py}, tests/test_requests.py
- Next: волна F; выкладка и пробная заявка с письмом.

## 2026-12-23 · превью «Картинок» больше не упираются в предел соединений
- What: в шаблоне nginx у `/blobs/` свой счётчик `mr_file_conns` (200) вместо общих 40 соединений. Пробный nginx, 60 запросов файлов и один к API: раньше 429 получили 20 и он, теперь все 200.
- Why: лог личного сервера: 429 получал сам владелец, в HTTP/2 каждый запрос считается соединением. Остальные отказы на `/login` пришли от посторонних адресов.
- Files: deploy/nginx-model-router.conf, deploy/nginx-add-blobs.py (вносит блок в живой конфиг), tests/test_nginx_add_blobs.py, deploy/DEPLOY.md, AGENTS/SPEC.md
- Next: стоит на обеих установках, на личном сервере владелец видит все превью; настроить там почту.

## 2026-12-22 · сводка проекту на почту, /v1 на карточке, подписки после лимита
- What: `report_every` (day, week) шлёт на почту проекта запросы, ошибки и расход за период; карточка показывает адрес `/v1`, имена моделей и пример curl; модели по подписке отвечают и после исчерпания лимита; `/blobs/` получил свой предел в шаблоне nginx, счётчик неверных токенов больше не перебирает всю таблицу на каждой попытке.
- Why: ответы владельца по остатку плана и его просьба о сводке.
- Files: router_mcp/projects/reports.py, router_mcp/{storage/projects.py,notify/service.py,app.py,routing/router.py,web/brake.py,web/static/js/pages/projects.js}, deploy/nginx-model-router.conf, tests/test_reports.py
- Next: перенести блок `/blobs/` в nginx обеих установок, посмотреть карточку в браузере.

## 2026-12-22 · оплаченные ошибки со стоимостью у OpenRouter, DeepSeek и Claude API
- What: те же три ошибки сохраняют токены и стоимость. DeepSeek и Claude считаются по ценам реестра, OpenRouter по сумме `usage.cost`, без неё стоимости нет. Отказ Claude до начала ответа пишется со стоимостью только в категориях, которые Anthropic оплачивает (`BILLED_REFUSALS`).
- Why: просьба владельца; лимит проекта не видел таких списаний.
- Files: router_mcp/adapters/{openrouter,deepseek,claude_api}.py, tests/test_charged_failures.py, AGENTS/SPEC.md, docs/adr/0011-projects-tokens-limits.md
- Next: личный сервер владелец обновил в тот же день; посмотреть там первую строку `response_truncated`.

## 2026-12-22 · оплаченные ошибки пишутся со стоимостью
- What: ответ `openai-compat`, который закончился `response_truncated`, `content_filter` или `empty_response`, но пришёл с `usage`, сохраняет в журнале токены и стоимость и идёт в лимит проекта. Вторая установка на `b7eaf8f`, две живые обрезанные записи (77, 78) сошлись с caps.
- Why: решение владельца; BotHub списывал за такие ответы, а лимит проекта этого не видел.
- Files: router_mcp/{domain/errors.py,adapters/openai_compat.py,routing/router.py}, tests/test_caps_debit.py, AGENTS/SPEC.md, docs/adr/0011-projects-tokens-limits.md
- Next: то же для OpenRouter, DeepSeek и Claude API, если владелец захочет.

## 2026-12-22 · стоимость BotHub берётся из caps в ответе
- What: у подключения поле `caps_price`; с ним адаптер просит списание в каждом текстовом запросе и записывает caps × цену раньше множителя и цен реестра. Вторая установка обновлена до `b762253`, поле 216; шесть живых запросов, два из них потоком через `/v1`, записаны точно по caps.
- Why: решение владельца; множители устаревают, а glm-5.3 приходит без `usage.cost`.
- Files: router_mcp/{providers.py,accounting/cost.py,adapters/openai_compat.py,routing/router.py,storage/database.py,web/}, tests/test_caps_debit.py, AGENTS/SPEC.md, docs/adr/0011-projects-tokens-limits.md
- Next: стоимость ответа, который оборвался после списания (`response_truncated`).

## 2026-12-22 · стоимость BotHub сверена с выпиской, цены есть у всех четырёх моделей
- What: 29 строк выписки сопоставлены с журналом, учтённые рубли сошлись (0,03158 против 0,0316), caps стоит ровно 216 ₽ за миллион; на второй установке поставлены множители 61,28, 153,21, 116,44 и цены glm-5.3 160,82 / 505,4 ₽ за млн токенов. BotHub отдаёт списанные caps в ответе по `bothub.include_usage`.
- Why: владелец попросил проверить стоимость BotHub; glm-5.3 с 2026-12-21 приходит без `usage.cost`, множителю не на что умножаться.
- Files: docs/adr/0011-projects-tokens-limits.md, AGENTS/STATE.md
- Next: по слову владельца брать стоимость из `usage.bothub.caps` вместо множителей.

## 2026-12-22 · модель по умолчанию из каталога поставщика, слагов в коде нет (ADR-0014)
- What: колонка `catalog_rank` (порядок `priority` из каталога Codex); запрос с поставщиком без модели и ведущая картинки берут первую по нему; `CODEX_IMAGE_MAIN_MODEL` пуст, `CODEX_COMMAND` без `--model`, `CODEX_CLIENT_VERSION=999.0.0`.
- Why: просьба владельца не держать модели в коде: gpt-5.6-sol пропала, а версия 0.146.0 показывала одну модель из девяти. Модели по умолчанию у бэкенда нет, запрос без модели даёт 400.
- Files: router_mcp/{config,bootstrap}.py, router_mcp/adapters/codex_oauth.py, router_mcp/routing/router.py, router_mcp/registry/{models,service}.py, router_mcp/storage/database.py, router_mcp/mcp_server/serialize.py, tests/test_codex_default_model.py, docs/adr/0014-*.md, AGENTS/SPEC.md, .env.example
- Next: на личном сервере при включении codex-oauth убрать из `.env` старые `CODEX_IMAGE_MAIN_MODEL`, `CODEX_CLIENT_VERSION`, `--model` в `CODEX_COMMAND`.

## 2026-12-22 · ChatGPT через OAuth работает на второй установке
- What: владелец вошёл в аккаунт, `codex-oauth` включён, каталог дал 10 строк; живьём прошли текст (gpt-6-luna, gpt-6.2-sol), веб-поиск и картинка (записи 60–63). Ведущая картинки там gpt-6-luna.
- Why: просьба владельца; gpt-5.6-sol, значение по умолчанию в коде, в каталоге аккаунта больше нет, и синк погасил её строку.
- Files: AGENTS/STATE.md, AGENTS/HISTORY.md
- Next: сменить gpt-5.6-sol в `config.py` и `.env.example`; выдать модели проекту по слову владельца.

## 2026-12-22 · прокси только для codex-oauth, обновление токена под замком
- What: `CODEX_PROXY_URL` ведёт через HTTP-прокси запросы и обновление токена codex-oauth, остальных поставщиков не задевает; параллельные запросы с истёкшим токеном обновляют его один раз; отказ прокси читается как `provider_unavailable`.
- Why: владелец подключает ChatGPT на второй установке, а OpenAI отвечает её прямому адресу 403 `unsupported_country_region_territory`; refresh-токен одноразовый, гонка могла отозвать вход.
- Files: router_mcp/{config,bootstrap}.py, router_mcp/adapters/codex_oauth.py, tests/test_codex_proxy_refresh.py, .env.example, AGENTS/SPEC.md, AGENTS/STATE.md
- Next: вход владельца в ChatGPT на второй установке, затем каталог, текст и картинка через роутер.

## 2026-12-22 · инструкция для администратора и владельца проекта
- What: `docs/user-guide.ru.md`: приглашение, заявка, одобрение, токен, подключение тремя способами (`/v1`, MCP, REST), работа с моделями, лимит, ошибки, сопровождение проекта. Примеры запросов проверены на второй установке токеном пробного проекта.
- Why: владелец попросил инструкцию по порядку регистрации проекта, подключению и использованию.
- Files: docs/user-guide.ru.md, README.md, AGENTS/STATE.md
- Next: если инструкцию раздают людям, подставить адрес установки вместо `router.example`.

## 2026-12-21 · `/v1` стоит на второй установке и проверен через BotHub
- What: служба обновлена кнопкой консоли до `f0997b7`. Официальный клиент OpenAI, напрямую и через nginx, на `deepseek-v4.1-flash` и `glm-5.3` BotHub: ответ, поток с `usage`, вызов функции и ответ после него, JSON-режим; оборванный клиентом поток закрылся `ok` с 556 токенами. Шаблон nginx хоста получил блок `/v1/`, проверен на отдельном nginx.
- Why: владелец сказал выложить и проверить живым запросом через BotHub.
- Files: AGENTS/STATE.md, docs/adr/0013-openai-shaped-door.md; записи хоста в закрытом репозитории
- Next: личный сервер по слову владельца; локальная модель через `/v1` на установке, когда включат `ollama-aichat` (владелец выключил сервер).
- Verified: владелец поставил блок `/v1/` в nginx в тот же день; по публичному имени из 120 одновременных запросов 64 прошли, 56 получили 429 `too_many_requests` в формате роутера, после паузы 200, поток через BotHub проходит.

## 2026-12-21 · вход в формате OpenAI, `/v1` (пункт 54, ADR-0013; на установки не выложено)
- What: `GET /v1/models` и `POST /v1/chat/completions` с `stream`, `tools`, `response_format` и ошибками в формате OpenAI; ключом служит токен проекта, запрос идёт через тот же `dispatch`, так что выдача моделей, периметр, лимит, подмена и журнал общие с `/mcp` и `/api/v1`. Адаптер `openai-compat` пропускает всю схему чата OpenAI, возвращает вызовы функций и отдаёт ответ потоком; остальные адаптеры отвечают целиком, а на `tools` отказывают до вызова. Имя `подключение/модель` выбирает сервер, когда id выдан у двух. Проверено официальным клиентом OpenAI на пробном экземпляре с локальной Ollama; 32 новых теста, всего 868.
- Why: владелец попросил, чтобы сервис, настроенный на BotHub или другой сервис по стандартному API, переходил на роутер сменой адреса и ключа.
- Files: router_mcp/web/openai_api.py, router_mcp/domain/stream.py, router_mcp/adapters/openai_compat.py, router_mcp/adapters/base.py, router_mcp/routing/router.py, router_mcp/app.py, router_mcp/web/views.py, deploy/nginx-model-router.conf, router_mcp/domain/messages.py, tests/test_openai_api.py, tests/test_projects.py, docs/adr/0013-openai-shaped-door.md, AGENTS/SPEC.md, docs/project-tokens-for-clients.md
- Next: выкладка по слову владельца и блок `/v1/` в nginx; живой запрос через BotHub; дальше по спросу `/v1/embeddings`, картинки и звук, псевдонимы моделей.
- Fixes-on-the-fly: независимая проверка до коммита нашла семь дефектов, главный из них: клиент обрывал поток, прогон отменялся без расхода и ответ уходил мимо лимита проекта (теперь прогон доходит до конца и считается). Остальные: история в формате OpenAI терялась у адаптеров, читающих строки; имя `подключение/модель` совпадало с id со своей косой чертой; base64 попадал в журнал под другими ключами; оценка токенов писалась как `computed`; поток при подмене называл запрошенную модель. Заодно: несовпадение задачи и модели отвечает 400 вместо 500; запрос с id и подключением получает названную пару; тесты `test_projects.py` закрывают свои базы.

## 2026-12-03 · обновление кнопкой проверено под launchd
- What: на второй установке служба обновила себя с `dad078b` до `5f5932d` по заявке из консоли (через API, пользователь `agent`): подтянула ветку, проверила импорт, остановила процесс, launchd поднял новый, `/health` ответил; всё за четыре секунды. Исполнитель, запущенный службой в своём сеансе, пережил её остановку; копия базы `router.db.before-update-dad078b-…` снята; после обновления карточка показывает один коммит на диске и в работе, кнопка обновления погасла.
- Why: до этого работа под launchd была только предположением из пробного экземпляра.
- Files: AGENTS/STATE.md
- Next: первое нажатие на личном сервере проверит единицу пути systemd; возврат прежнего кода под launchd и обновление со сменой зависимостей вживую не проверены.

## 2026-12-03 · пункт 53 на обеих установках
- What: вторая установка обновлена с `81899d6` до `dad078b` прежним порядком (копия базы, `git pull`, проверка импорта, остановка процесса, launchd поднял новый за две секунды). Служба под launchd сама выбрала режим `direct`, проверка обновлений из консоли прошла: исполнитель запустился от службы и дотянулся до GitHub. Личный сервер владелец обновил сам по `deploy/DEPLOY.md`, с единицами обновления и `SELF_UPDATE=request`; кнопки на «Обзоре» у него появились.
- Why: владелец сказал выложить.
- Files: AGENTS/STATE.md
- Next: само обновление кнопкой под launchd, этим же коммитом как новым в ветке; на личном сервере первое нажатие проверит единицу пути systemd.

## 2026-12-03 · обновление службы из консоли (пункт 53, ADR-0012; на установки не выложено)
- What: на «Обзоре» карточка «Версия и обновление»: работающий коммит, проверка новых коммитов ветки, кнопка «Обновить и перезапустить». Работу делает отдельный процесс `python -m router_mcp.selfupdate`: подтягивает ветку, переводит код только вперёд, при смене `pyproject.toml` ставит зависимости, проверяет импорт, останавливает службу, ждёт `/health` и возвращает прежний коммит, если ответа нет. Запускает его сама служба (`SELF_UPDATE=auto` под launchd) или хост через единицу пути systemd (`request`).
- Why: владелец попросил обновление из веб-интерфейса и оставил выбор места; под ужесточённой единицей systemd служба не может писать в свой код, поэтому исполнитель отдельный.
- Files: router_mcp/selfupdate/runner.py, router_mcp/selfupdate/service.py, router_mcp/web/api.py, router_mcp/web/templates/overview.html, router_mcp/web/static/js/pages/overview.js, router_mcp/config.py, deploy/model-router-mcp-update.path, deploy/model-router-mcp-update.service, deploy/DEPLOY.md, docs/adr/0012-update-from-the-console.md, tests/test_selfupdate.py
- Next: выкладка по слову владельца; первая проверка под launchd на второй установке и первая проверка единиц systemd на личном сервере.
- Fixes-on-the-fly: независимая проверка до коммита нашла восемь дефектов, все закрыты (перечень в ADR-0012); заглушка DOM в тестах страниц получила `confirm` и `location`, как в браузере.

## 2026-12-02 · волна D на второй установке, проверена живыми запросами
- What: служба второй установки обновлена с `0ff338e` до `81899d6` (копия базы перед миграцией, перезапуск без sudo); подключению BotHub задана валюта `RUB`, приняты gpt-4.1-mini и deepseek-chat с множителями 60,4 и 151. Проверено запросами: курс служба прочитала сама, суммы BotHub записаны в рублях (источник `provider`), проект `invite-check` с лимитом 0,02 ₽ получил письма о 80 и 100 процентах, потом отказ 402 на платных моделях, а локальная `qwen3:14b` отвечала дальше; множителя и валюты токен проекта не видит. Потрачено около 0,03 ₽.
- Why: владелец сказал выложить и разрешил проверить настоящими запросами.
- Files: AGENTS/STATE.md, docs/adr/0011-projects-tokens-limits.md
- Next: владелец выгружает выписку кабинета BotHub, по ней сверяются записи журнала 24–30 и снимаются множители для deepseek-v4.1-flash и glm-5.3; выкладка на личный сервер по его слову.
- Fixes-on-the-fly: после проверки лимит с `invite-check` снят, выдача моделей возвращена к прежней.

## 2026-12-02 · волна D из ADR-0011: рубли и месячный лимит проекта (на установки не выложено)
- What: у подключения валюта (`USD` или `RUB`) и запасной множитель, у модели свой множитель к сумме поставщика; каждая оценённая запись журнала получает `cost_rub` по курсу Банка России (таблица `fx_rates`, чтение после запуска и раз в шесть часов, ручное значение в «Подключениях»); у проекта `limit_rub` на календарный месяц по UTC и пороги писем; исчерпанный лимит отвечает `limit_exceeded` (402) на всё, что может стоить денег, локальные бесплатные модели работают дальше; при пороге уходит письмо на `contact_email` проекта и оповещение оператору `limit_threshold`. Лимит можно задать при одобрении приглашения. 35 новых тестов, всего 796.
- Why: владелец сказал начинать волну D; без неё на второй установке нельзя выдавать модели BotHub под ограничение по деньгам.
- Files: router_mcp/accounting/cost.py, router_mcp/accounting/fx.py, router_mcp/projects/limits.py, router_mcp/routing/router.py, router_mcp/storage/database.py, router_mcp/storage/projects.py, router_mcp/notify/service.py, router_mcp/web/api.py, router_mcp/web/static/js/pages/, tests/test_limits.py, AGENTS/SPEC.md, docs/adr/0011-projects-tokens-limits.md
- Next: выкладка по слову владельца; на второй установке валюта и множители BotHub и сверка одной записи с выпиской кабинета; спросить владельца, должны ли локальные модели отвечать после исчерпания лимита; волна E.
- Fixes-on-the-fly: независимая проверка до коммита нашла пять дефектов, все закрыты: множитель в разбивке стоимости и в пробном плане для токена проекта; нулевая строка внешнего поставщика считалась бесплатной после лимита; закреплённая модель с локальным двойником получала отказ; `FX_SOURCE` с опечаткой продолжал ходить к банку; долларовое подключение с множителем попадало в «разошлось с поставщиком». Первое чтение курса вынесено из запуска в таймер. Вживую проверено только чтение курса (83,0415 ₽ на 2026-12-02).

## 2026-12-02 · `Retry-After` называет остаток окна
- What: `Brake.retry_after` считает секунды до конца блокировки; ответ `too_many_attempts` на неизвестные токены и на неверные коды приглашений отдаёт это число в `Retry-After` и `retry_after_s`. Раньше там всегда стояло 600. `STATE.md` сокращён со 181 строки до 150. 3 новых теста, всего 761.
- Why: проверка правок пункта 52 показала расхождение со SPEC: там обещан остаток окна, а блокировка кончается через десять минут после первой из десяти ошибок.
- Files: router_mcp/web/brake.py, router_mcp/app.py, router_mcp/web/invites.py, tests/test_token_brake.py, AGENTS/STATE.md
- Next: обновить службу второй установки; из той же проверки остались `/blobs/` без `limit_req` и чистка счётчика при потоке с тысяч адресов.

## 2026-12-02 · отказ nginx по пределу приходит в виде ошибки роутера
- What: в шаблоне nginx именованное место `@too_many_requests` отдаёт 429 с конвертом ошибки (`code: too_many_requests`, `retry_after_s: 1`, заголовок `Retry-After`) на `/mcp`, `/api/` и `/api/v1/invite/`; страница входа и страница приглашения остаются с обычной страницей nginx. Путь приглашений разделён на два места. Тест сверяет строку из шаблона с ключами конверта.
- Why: после установки пределов на второй установке 429 приходил страницей HTML, а клиент MCP и агент читают `code` и `retry_after_s`.
- Files: deploy/nginx-model-router.conf, deploy/DEPLOY.md, tests/test_token_brake.py, AGENTS/SPEC.md
- Next: владелец ставит шаблон на второй установке повторным запуском скрипта и переносит строки на личный сервер.

## 2026-12-02 · запросы без доступа ограничены по адресу
- What: шлюз считает неизвестные токены по адресу клиента и после десяти за десять минут отвечает 429 с `Retry-After`, не обращаясь к базе; живой токен с того же адреса проходит. В шаблоне nginx счётчики запросов (`mr_calls` на `/mcp` и `/api/`, `mr_doors` на вход и приглашения) и предел в 40 соединений с адреса. 8 новых тестов, всего 758.
- Why: владелец напомнил, что личный сервер виден из интернета и его могут заспамить запросами. Ограничение частоты до этого стояло только на входе в консоль.
- Files: router_mcp/app.py, router_mcp/projects/service.py, router_mcp/storage/projects.py, router_mcp/web/views.py, deploy/nginx-model-router.conf, deploy/DEPLOY.md, tests/test_token_brake.py, tests/conftest.py, AGENTS/SPEC.md
- Next: владелец переносит строки ограничений в живую конфигурацию nginx личного сервера и ставит шаблон на второй установке; после этого посмотреть в журнале nginx, не попадает ли под 429 честный клиент.
- Fixes-on-the-fly: проверка на пробном nginx показала, что тело до 50 МБ принимается и от запроса без доступа. Отсечь его в nginx нельзя: достаточно выдуманного заголовка с токеном. Оставлено под счётчиками запросов, записано в SPEC.

## 2026-12-02 · новый проект приходит по приглашению
- What: администратор выпускает одноразовую ссылку (`mri_…`, хранится отпечатком); держатель заполняет заявку на странице `/invite/<код>` или запросами `/api/v1/invite/<код>`, задаёт вопросы в переписке и после одобрения один раз забирает токен проекта. Сторона администратора: `/api/v1/invites` и экран «Приглашения». `/llms.txt` и страница входа говорят, что доступ выдаётся по приглашению, без контактов. 55 новых тестов, всего 750.
- Why: как появляется сам проект, в ADR-0011 не было, токен шёл через оператора и мессенджер. Открытую форму владелец отклонил: личный сервер виден из интернета. Он же попросил, чтобы приглашение мог готовить и заполнять агент, спрашивая человека.
- Files: router_mcp/projects/invites.py, router_mcp/storage/invites.py, router_mcp/web/invites.py, router_mcp/web/brake.py, router_mcp/web/templates/invite.html, router_mcp/web/templates/invites.html, router_mcp/web/static/js/pages/invites.js, router_mcp/web/discovery.py, router_mcp/notify/service.py, router_mcp/app.py, tests/test_invites.py, docs/adr/0011-projects-tokens-limits.md, AGENTS/SPEC.md
- Next: выложить на вторую установку и завести первый проект приглашением по слову владельца; защита от потока запросов без токена (nginx `limit_req`, счётчик неудачных токенов).
- Fixes-on-the-fly: таблицы приглашений свои, не `project_requests` волны E: у приглашения ещё нет проекта. После одобрения строка несёт `project_id`.

## 2026-12-01 · закреплённые хосты сверяются со списком OpenRouter
- What: `list_model_hosts` у адаптера OpenRouter, сравнение в `registry/pins.py`, проверка после каждой синхронизации и при сохранении `provider_routing`; строка в «Списке работы», предупреждение в карточке модели, сообщение `pinned_hosts_gone`; 18 новых тестов, всего 679.
- Why: с 2026-11-30 у GLM 5.3 Flash из четырёх закреплённых хостов остался один Novita, прод отказал posinus в 245 из 834 запросов с 429, и узнали об этом только по оповещениям об ошибках.
- Files: router_mcp/registry/pins.py, router_mcp/registry/service.py, router_mcp/adapters/openrouter.py, router_mcp/notify/service.py, router_mcp/web/health.py, router_mcp/web/api.py, tests/test_pinned_hosts.py, AGENTS/SPEC.md
- Next: выкачено на личный сервер в тот же день, список хостов GLM оператор уже сменил; доставку `pinned_hosts_gone` проверить на первом настоящем расхождении.

## 2026-12-01 · `STATE.md` сокращён до живой картины, старое в архиве
- What: прежний `STATE.md` (110 КБ, пункты с июля) перенесён без изменений в `AGENTS/archive/STATE-until-2026-12-01.md`; новый держит две установки, состояние волн ADR-0011, правила, которые легко забыть, планы и открытые вопросы. В `AGENTS.md` записано, что файл переписывается и держится в пределах 150 строк.
- Why: файл рос добавлением вместо перезаписи, раздел «Дальше» наполовину состоял из закрытых пунктов; владелец предложил отсечь старое с момента, когда роутер стали делать для корпоративной сети.
- Files: AGENTS/STATE.md, AGENTS/archive/STATE-until-2026-12-01.md, AGENTS.md
- Next: первый проект на второй установке по слову владельца; волна D.
- Fixes-on-the-fly: из открытых вопросов убраны два закрытых (имя поддомена для nginx, живой ключ OpenRouter); в `AGENTS/ENV.md` уточнено, где лежат записи хоста второй установки.

## 2026-12-01 · сервис сам говорит, как к нему подключаться
- What: без токена открыты `GET /llms.txt` (адрес MCP, транспорт, заголовок с токеном проекта, пример настройки клиента) и `/.well-known/*` с ответом 404 в JSON; каждый 401 несёт `WWW-Authenticate: Bearer` и `hint` со ссылкой на `/llms.txt`; на странице входа строка для программ и агентов. Об установке эти ответы ничего не сообщают.
- Why: сторонняя сессия проверяла `/mcp` на второй установке, получила 401 без заголовка и не поняла, как войти; `/.well-known/*` уводил MCP-клиента на HTML-форму входа.
- Files: router_mcp/web/discovery.py, router_mcp/web/views.py, router_mcp/domain/errors.py, router_mcp/web/auth.py, router_mcp/app.py, router_mcp/web/templates/login.html, tests/test_discovery.py, AGENTS/SPEC.md, docs/project-tokens-for-clients.md
- Next: обновить службу второй установки и проверить ответы по публичному имени; первый проект там же.

## 2026-11-28 · строка, снятая оператором, остаётся снятой
- What: «Снять с учёта» и чистка неподтверждённых строк пишут `retired_by = 'operator'`; синхронизация такую строку не возвращает ни при `full`, ни при `browse` (`SyncReport.kept_retired`). В консоли кнопка «Вернуть в реестр» для снятых строк, снятую строку можно заново взять из ответа поставщика, в отчёте синхронизации и в состоянии строки видно «снята вручную».
- Why: решение владельца. При зеркальном каталоге снятая модель эмбеддингов возвращалась в пул чата при следующей синхронизации, а постоянной кнопки возврата не было вовсе (только «отменить» на 8 секунд).
- Files: router_mcp/registry/service.py, router_mcp/storage/database.py, router_mcp/web/api.py, router_mcp/web/static/js/pages/models.js, router_mcp/web/static/js/pages/connections.js, router_mcp/web/templates/models.html, router_mcp/web/templates/connections.html, tests/test_registry_sync.py, tests/test_openai_compat.py, AGENTS/SPEC.md
- Next: открыть страницу «Модели» в браузере и проверить обе кнопки; волна D.

## 2026-11-28 · почтовый канал проверяет сертификат сервера
- What: `EmailChannel` передаёт в `starttls()` контекст `ssl.create_default_context()`: сертификат и имя сервера проверяются до отправки пароля. Частный удостоверяющий центр задаётся через `SSL_CERT_FILE`.
- Why: `smtplib` без контекста не проверяет ни сертификат, ни имя, и пароль ящика мог уйти тому, кто ответит вместо почтового сервера. Замечено при настройке почты на второй установке.
- Files: router_mcp/notify/email.py, tests/test_notify.py, .env.example, AGENTS/SPEC.md, AGENTS/STATE.md, docs/wave-b-plan.md
- Next: решить, держится ли снятие строки оператором при каталоге `full`. vLLM и схемы картинок BotHub владелец отложил.

## 2026-11-28 · волна B на службе второй установки: живая проверка
- What: служба обновлена до `205d7fe`; вживую ответили две модели BotHub (`estimated`) и модель Ollama, проект с `perimeter_only` получил `outside_perimeter` на BotHub и ответ изнутри по REST и MCP, письмо об отказе дошло; в форму подключения добавлены правило идентификатора и совет про каталог «по запросу».
- Why: шаг 7 плана волны; при проверке запрос без модели по пробному плану уходил на модель эмбеддингов из списка Ollama.
- Files: router_mcp/web/templates/connections.html, AGENTS/SPEC.md, AGENTS/STATE.md, docs/adr/0011-projects-tokens-limits.md, docs/wave-b-plan.md
- Next: push; живой запрос в vLLM; решить, держится ли снятие строки оператором при каталоге `full`.

## 2026-11-28 · волна B из ADR-0011: поставщики строками, периметр, `default_params` (в `main` не отправлено)
- What: адаптер `openai-compat` (чат, каталог, картинки) по экземпляру на строку; `ProviderRows` собирает и пересобирает адаптеры без перезапуска; колонки `perimeter`, `catalog_scope`, `perimeter_only`, `default_params`; отказ `outside_perimeter` в `ModelRouter` и суженные списки; `PROVIDER_<ID>_API_KEY` больше не роняет запуск; форма подключения, колонка периметра, флажок проекта и поле параметров в консоли; 26 новых тестов, всего 655.
- Why: волна B по `docs/wave-b-plan.md`; на второй установке основные модели локальные и BotHub. Решения владельца: стоимость BotHub до волны D пишется в долларах как оценка, эмбеддинги и переранжирование пока не нужны.
- Files: router_mcp/adapters/openai_compat.py, router_mcp/providers.py, router_mcp/routing/router.py, router_mcp/storage/database.py, router_mcp/storage/projects.py, router_mcp/config.py, router_mcp/web/api.py, router_mcp/web/static/js/pages/, tests/test_openai_compat.py, AGENTS/SPEC.md, docs/adr/0011-projects-tokens-limits.md
- Next: коммит и push; обновить службу на второй установке, завести строки, проверить вживую шлюз и vLLM; схемы картинок BotHub.
- Fixes-on-the-fly: бесплатная строка с кэшированными токенами в `usage` писалась как `estimated` (нашлось на Ollama), теперь `computed`.

## 2026-11-28 · вторая установка работает как служба; две правки под macOS
- What: `mcp>=1.2.0,<2` в `pyproject.toml` (свежая установка брала 2.x и не стартовала: `No module named 'mcp.server.fastmcp'`); `deploy/fetch-models.sh` сам сравнивает хеш, потому что `sha256sum --check --status` есть только в GNU. Служба на второй установке запущена под launchd за nginx хоста; её шаблоны и порядок установки лежат в закрытом репозитории администрирования того хоста, не здесь.
- Why: пользователь попросил развернуть роутер на новой машине; оба дефекта всплыли при первой установке на macOS.
- Files: pyproject.toml, deploy/fetch-models.sh, AGENTS/ENV.md, AGENTS/STATE.md
- Next: волна B по `docs/wave-b-plan.md`; служба из волны C уже стоит, в C остаётся только то, что имеет смысл держать в этом репозитории.

## 2026-11-27 · план волны B для сессии на новой установке
- What: заметка `docs/wave-b-plan.md`: состав волны, порядок, что отложено до D и F, восемь мест, где легко ошибиться.
- Why: волну B пользователь продолжит в другой сессии, на сервере с локальными моделями и BotHub; памяти этой сессии там нет.
- Files: docs/wave-b-plan.md, AGENTS/STATE.md
- Next: волна B по заметке; до начала решить, как писать стоимость BotHub до волны D и где лежат ключи `PROVIDER_<ID>_API_KEY`.

## 2026-11-26 · волна A выкачена на прод, идёт переключение клиентов
- What: `deploy.sh` в 18:18 UTC, коммит `927e583`; миграция прошла (три таблицы, индекс, 19 записей консоли привязаны к `console`); вход проверен на проде: с loopback и снаружи без токена 401, страница входа открывается.
- Why: пользователь сказал «Выкатить сейчас», зная, что три клиента будут получать 401 до раздачи токенов.
- Files: AGENTS/STATE.md, docs/project-tokens-for-clients.md, docs/adr/0011-projects-tokens-limits.md
- Next: оператор заводит проекты posinus, librarian, agentish в «Проектах», привязывает старые записи, выдаёт модели и токены; agentish нужна правка заголовка; затем волна B.

## 2026-11-26 · волна A из ADR-0011: проекты, токены, выдача моделей (на прод не выкачено)
- What: таблицы `projects`, `project_tokens`, `project_models`, `request_logs.project_id`; один `GateMiddleware` (на `/mcp` только токен проекта, пропуск с loopback и общий `AUTH_TOKEN` сняты); выдача проверяется в `ModelRouter` на всех путях, списки и расход для токена сужены; ручки `/projects*`, инструмент `get_project`, раздел «Проекты» и фильтр «Проект» в журнале.
- Why: пользователь прочёл ADR-0011 и сказал начинать волну A; без неё нельзя ни выдавать модели, ни считать лимиты, ни ставить вторую установку.
- Files: router_mcp/app.py, router_mcp/domain/caller.py, router_mcp/routing/router.py, router_mcp/storage/projects.py, router_mcp/projects/service.py, router_mcp/web/access.py, router_mcp/web/api.py, router_mcp/web/static/js/pages/projects.js, tests/test_projects.py, AGENTS/SPEC.md
- Next: выкатка по слову пользователя (с неё три клиента получают 401 до выдачи токенов); затем волна B.

## 2026-11-26 · множитель BotHub снят с выписки: он свой у каждой модели
- What: три пробных запроса сверены с выпиской кабинета: списание в caps пропорционально `usage.cost`, gpt-4.1-mini 280 612,5 caps за доллар, deepseek-chat ровно в 2,5 раза больше, cap около 0,000215 руб.; в ADR `cost_factor` перенесён на строку реестра (рубли за единицу `usage.cost`), валюта поставщика BotHub рубль.
- Why: один множитель на поставщика ошибался бы в 2,5 раза, лимит в рублях на нём держать нельзя.
- Files: docs/adr/0011-projects-tokens-limits.md, AGENTS/STATE.md
- Next: пользователь читает ADR; затем волна A.

## 2026-11-26 · BotHub проверен живым ключом, ADR-0011 уточнён
- What: три платных запроса к шлюзу BotHub: формат ответа как у OpenRouter, `usage.cost` это долларовая цена первичного поставщика, списание BotHub интерфейс не отдаёт; в ADR добавлены `cost_factor` у поставщика и `default_params` у строки реестра, уточнены приоритет на vLLM и открытые вопросы (TLS решён).
- Why: пользователь дал ключ и описание одного локального сервера; вопрос «в чём BotHub считает деньги» держал учёт в рублях.
- Files: docs/adr/0011-projects-tokens-limits.md, AGENTS/STATE.md
- Next: пользователь смотрит в кабинете BotHub списания за три пробных запроса; затем волна A.

## 2026-11-26 · решение по проектам, токенам и корпоративной установке (без кода)
- What: ADR-0011 (проект со своим токеном, списком моделей, лимитом в рублях и почтой; поставщики строками с отметкой периметра; очередь и уступка хозяину сервера; распределение аренды; установка на macOS), требования 42–49 и раздел planned в SPEC, инструкция для posinus, librarian и agentish.
- Why: пользователь готовит вторую установку в закрытой сети на macOS с локальными серверами моделей и BotHub; личную установку ломать нельзя, общий токен снимается одним деплоем.
- Files: docs/adr/0011-projects-tokens-limits.md, docs/project-tokens-for-clients.md, AGENTS/SPEC.md, AGENTS/STATE.md
- Next: пользователь читает ADR и отвечает на открытые вопросы; затем волна A (проекты, токены, единая проверка).

## 2026-11-17 · /public/blobs отвечает на HEAD
- What: маршрут подписанных ссылок принимает GET и HEAD (та же проверка подписи), тест на HEAD.
- Why: nano-banana-2 на Replicate падал с Invalid JWT Signature только на наших ссылках (HEAD давал 405), с чужими ссылками и base64 проходил.
- Files: router_mcp/web/api.py, tests/test_public_blobs.py, AGENTS/SPEC.md
- Next: повтор упал так же (HEAD Replicate не шлёт). 2026-11-20 Replicate починил ключ, запуски по нашей ссылке проходят.

## 2026-10-01 · вход в консоль на странице /login вместо Basic
- What: `web/auth.py` (htpasswd apr1/{SHA}/bcrypt, HMAC-cookie, троттлинг), `WebAuthMiddleware`, шаблон `login.html`, кнопка «Выйти», 401 в api.js ведёт на /login; nginx-шаблон без auth_basic.
- Why: окно Basic менеджер паролей заполнял не всегда.
- Files: router_mcp/{config,app}.py, router_mcp/web/{auth.py,templates/login.html,templates/base.html,static/app.css,static/js/core/api.js}, deploy/{nginx-model-router.conf,DEPLOY.md}, tests/test_web_login.py, AGENTS/SPEC.md
- Next: оператор включает `WEB_AUTH_HTPASSWD` на проде и снимает auth_basic в nginx.

## 2026-09-27 · хосты OpenRouter закрепляются в строке реестра
- What: поле `provider_routing` в `registry_models` (ручное, переживает синхронизацию), адаптер шлёт его как `provider`, PATCH с проверкой ключей, поле в карточке модели, хост ответа в ленте прогона; GLM 5.3 Flash закреплён за gmicloud/novita/morph/phala (fp8), цена ручная по Morph.
- Why: GLM раскидывался по ~30 хостам с разницей цен до 7 раз, журнал занижал расход.
- Files: router_mcp/{registry/models,storage/database,adapters/openrouter,web/api,mcp_server/serialize}.py, web/static/js/pages/models.js, tests/test_openrouter_routing.py, tests/test_registry_patch.py, AGENTS/SPEC.md
- Next: через день сверить cost_mismatch и хосты в ленте у news-evaluator.

## 2026-09-27 · запись в кэш у OpenRouter по своей ставке
- What: `openai_shaped_usage` читает `prompt_tokens_details.cache_write_tokens`, `OpenRouterAdapter._parse_usage` передаёт `cache_write_tokens`; пересчёт 41 прод-строки GPT-5.6 Sol/Luna сошёлся с OpenRouter точно.
- Why: сверка журнала: запись в кэш шла по входной ставке, суммы занижались на 5–12%; у GLM 5.3 Flash причина другая (разброс цен провайдеров внутри OpenRouter), кода не трогали.
- Files: router_mcp/adapters/{base,openrouter}.py, tests/test_accounting.py
- Next: выбрать с пользователем, что делать с ценой GLM 5.3 Flash.

## 2026-09-21 · Jev на проде: строки заведены, decide проверен живьём
- What: прод обновлён 08:55 UTC (`522dc5e`); строки `typesafe/jev-1.13` и `~typesafe/jev-latest` заведены через `POST /api/v1/registry/models` (manual, задача text-to-decisions, вход $0,042 за 1M, выход $0, 32K); живой `POST /api/v1/decide` под `jev-deploy-check`: строка 26747 (jev-1.13, три вопроса, $0,00001932, у поставщика столько же, 508 мс) и 26748 (псевдоним, ответил `jev-1.13-20260917`, $0,000011844, 275 мс); cost_mismatch пуст, `decide` в инвентаре MCP.
- Why: закрыть просьбу пользователя добавить модель в роутинг и убедиться, что деньги сходятся с поставщиком.
- Files: AGENTS/STATE.md, AGENTS/HISTORY.md
- Next: рассказать agentish про `decide` и про имя `~typesafe/jev-latest`; при выходе нового Jev сверить цену псевдонима с `/models/{id}/endpoints`.

## 2026-09-21 · модель решений Jev: задача text-to-decisions и инструмент decide
- What: новая задача `text-to-decisions` (текст на входе, JSON с ответами на выходе, группа chat). `OpenRouterAdapter._decide` шлёт `{model, state, questions}` на `POST /systemone` (тот же вызов, что `/api/alpha/decisions`), проверяет форму вопросов (noul, choice, score) до запроса, возвращает `answers` и `served_model_id`. Инструмент MCP `decide`, ручка `POST /api/v1/decide`, шорткат `questions` и `state` на `/runs`, в консоли JSON-поля (тип `json` рисуется как textarea). Каталожный разбор понимает `text->decisions`, вендор берётся без тильды. Строки `typesafe/jev-1.13` и `~typesafe/jev-latest` заведены как manual (вход $0,042 за 1M, выход $0, контекст 32K).
- Why: просьба пользователя добавить typesafe/jev-1.13 и jev-latest. `/chat/completions` их отвергает с 400, а «typesafe/jev-latest» у OpenRouter не существует, псевдоним пишется `~typesafe/jev-latest`.
- Files: router_mcp/domain/task.py, adapters/openrouter.py, mcp_server/tools.py, web/{api,capabilities,labels}.py, web/static/js/pages/run.js, tests/test_openrouter_decisions.py, AGENTS/SPEC.md, README.md, AGENTS.md
- Next: выкатить на прод, завести обе строки через `POST /api/registry/models`, живая проверка `decide`, рассказать agentish про инструмент.

## 2026-09-19 · картинки OpenRouter считаются по сумме поставщика
- What: `OpenRouterAdapter._image_cost_override` — для задач text-to-image/image-to-image в обоих путях (`/chat/completions`, `/images`) `usage.cost` идёт в `RouterResponse.cost_override_usd`; строка журнала получает `cost_source: provider`, «≠» пропадает; без `usage.cost` — прежний расчёт по `image_price`; текстовые задачи не тронуты.
- Why: задача от agentish: gpt-image-2.5 биллится по знакам, одной цены за картинку нет — правка (строка 26200) записалась $0,005 против списанных $0,016921, потолок расходов семьи в agentish врал втрое.
- Files: router_mcp/adapters/openrouter.py, tests/test_openrouter_images.py, AGENTS/SPEC.md
- Next: прод обновлён 22:03 UTC (`e755443`); живая правка на sunburst (строка 26201) записала `cost_usd=0.032361 provider` = usage.cost, cost_mismatch пуст, /usage по пользователю сходится. Сказать agentish: потолок по total_usd теперь честный, старые строки 26199–26200 не пересчитаны.

## 2026-09-18 · sunburst живьём: цена замером $0.0066, обеим GPT Image добавлен image-to-image
- What: живой прогон text-to-image на `openai/gpt-image-2.5-sunburst` (строка 26172, 15,5 с, 1312×1199): провайдер списал $0.006605 (215 токенов картинки × $0.00003 + промпт), оценка $0.04 была завышена в 6 раз; обе строки перезаписаны upsert'ом (`POST /api/registry/models`) — задачи text-to-image + image-to-image, `image_price=0.0066` (sunburst — manual по замеру, flare — estimate по той же ставке).
- Why: просьба пользователя сверить цену живьём и включить правку картинок.
- Files: AGENTS/STATE.md, AGENTS/HISTORY.md
- Next: биллинг потокенный — сумма плавает с размером картинки, смотреть cost_mismatch; flare проверить своим прогоном.

## 2026-09-18 · GPT Image 2.5 Sunburst и Flare заведены на проде, codex-oauth выключен
- What: две manual-строки через консоль (`POST /api/registry/models`): openrouter, `openai/gpt-image-2.5-sunburst` и `openai/gpt-image-2.5-flare`, задача text-to-image, capability `images_api`, `image_price=0.04` как оценка (`price_source_kind=estimate`); поставщик `codex-oauth` выключен тумблером (`PATCH /api/registry/providers/codex-oauth`). Кода не трогали.
- Why: просьба пользователя — роутер отказывал незнакомой модели, сверка с OpenRouter читает GET /models, где GPT Image нет (как в своё время meta/muse-image); `/models/{id}/endpoints` обе модели знает.
- Files: AGENTS/STATE.md, AGENTS/HISTORY.md
- Next: уточнить $0.04 замером по первым прогонам (фильтр cost_mismatch); при надобности добавить задачу image-to-image — обе модели умеют править картинки.

## 2026-09-12 · повтор по ключу отдаёт исходный код ошибки
- What: `views.error_from_log(row, replayed=)` собирает ошибку из строки журнала (код из `error_code`, на старых строках из имени класса в `error_message`; тип, поставщик, модель, `provider_status`, `retriable`, флаг `replayed`); `RunRegistry` при повторе `client_request_id` из журнала отдаёт её вместо `code: replayed`; `run_from_log` использует тот же сборщик.
- Why: приложение при повторе ключа получало `replayed` и теряло исходный код, из-за чего не могло перейти на ветвление по `code` и держало разбор по словам.
- Files: router_mcp/web/{views,runs}.py, tests/test_runs.py, tests/test_web_views.py, AGENTS/SPEC.md
- Next: прод обновлён (`4c39ac1`): повтор ключа `replay-check-20260912` после рестарта вернул `unknown_model` + `replayed: true` без второй строки (23617); сказать приложению, что ветвление по `code` теперь держится и на повторе.

## 2026-09-12 · оповещения об ошибках: Telegram + почта, фильтр по кодам
- What: пакет `notify/` (Notifier с mute-списками по коду/приложению/метке и окном повторов, каналы Telegram Bot API и SMTP); роутер зовёт `notifier.failed` из `_log_error` для сбоя, закрывшего строку; новые ошибки `ContentFiltered`/`InsufficientCredits` и `provider_error_for` в base + адаптерах (replicate, openrouter, codex-oauth, claude_api); колонка `request_logs.error_code`; ручки `/notifications` и `/notifications/test`; карточка «Оповещения» на «Обзоре»; настройки `NOTIFY_*`.
- Why: просьба оператора: оповещать об ошибках в Telegram с возможностью добавить почту и не слать то, что не требует его внимания (отказ фильтра контента и т. п.); пустой баланс — как раз то, о чём слать.
- Files: router_mcp/notify/{__init__,service,telegram,email}.py, domain/errors.py, adapters/{base,replicate,openrouter,codex_oauth,claude_api}.py, routing/router.py, storage/database.py, config.py, bootstrap.py, web/{api,views}.py, web/templates/overview.html, static/js/pages/overview.js, tests/test_notify.py, tests/test_migrations.py, tests/js/run-pages.mjs, .env.example, AGENTS/SPEC.md
- Next: прод обновлён 11:05 UTC (`9b31dda`), оператор вписал токен и chat id, рестарт 11:20 UTC: «Notifications on: telegram», пробное доставлено, нарочный `unknown_model` (строка 23608) пришёл в Telegram; следить за первым настоящим сбоем и за тем, не глушит ли окно 10 мин что-то нужное.

## 2026-09-11 · фильтры журнала на «Картинках», общий компонент строки фильтров
- What: `/images` получил строку фильтров журнала (метка, поставщик, модель, приложение, статус, задача, канал, день) без группы тарификации и денежных/маршрутных флажков; `GET /logs/images` принимает `log_filters`; проводка фильтров вынесена в `components/log-filters.js`, журнал переведён на него.
- Why: просьба оператора: на странице картинок тот же набор фильтров, кроме совсем нерелевантных.
- Files: router_mcp/web/api.py, storage/database.py, web/templates/images.html, static/js/components/log-filters.js, static/js/pages/{images,logs}.js, tests/test_log_gallery.py, tests/js/run-pages.mjs, AGENTS/SPEC.md
- Next: прод обновлён 22:40 UTC (`489d579`): фильтры ленты и глубокая ссылка работают, журнал на общем компоненте цел; agentish-3 за день накопил 73 ошибки image-to-image (Replicate sensitive) — смотреть на стороне приложения.

## 2026-09-11 · журнал без закладок, запись в окне с ▲▼ и миниатюрами, экраны «Расход» и «Картинки»
- What: `/logs` открывается на строках; запись — `<dialog>` с ▲ «Запись #N» ▼ (соседи по фильтрам через `GET /logs/{id}/neighbors`, клавиши ↑↓) и полоской миниатюр запроса/ответа; «Расход» стал `/spend` с периодом и группировкой в адресе (`/logs?tab=spend` → 301); новый `/images` — все картинки журнала, сначала новые, подгрузка по скроллу, `GET /logs/images`; `GET /blobs/{ref}/thumb` рисует превью до 320 px через OpenCV с кэшем в памяти; `run_from_log` читает kind/mime вложения из расширения ref.
- Why: просьба оператора: журнал сразу на запросах, расход уровнем выше, детали отдельным окном с переходом по записям и миниатюрами, отдельная страница со всеми картинками.
- Files: router_mcp/web/{api,pages,views,thumbs}.py, storage/database.py, web/templates/{base,logs,spend,images}.html, static/js/pages/{logs,spend,images}.js, static/js/core/media.js, static/js/components/inspector.js, static/app.css, tests/test_log_gallery.py, tests/test_web.py, tests/js/{run-pages.mjs,fixtures/*}, tests/test_acceptance.py, AGENTS/SPEC.md
- Next: прод обновлён 22:21 UTC (`35ed7e0`): три страницы 200, старая ссылка 301, лента 95 карточек из 80 записей, окно 22771 с миниатюрой и ↑ на 22772, превью 60 КБ → 13 КБ с кэшем; следить за скоростью ленты на проде.

## 2026-09-10 · codex image: журнал пишет, чем рисовал бэкенд
- What: адаптер codex-oauth дочитывает поток картинки до `response.completed` (`_read_image_stream`, `DrawnImage`) и кладёт в `usage.raw` и `raw_meta` эхо бэкенда `backend_image_model`, `actual_size`, `actual_quality`; комментарии config/.env.example/SPEC говорят, что `CODEX_IMAGE_TOOL_MODEL` только имя строки реестра.
- Why: проверка gpt-image-2.5 показала, что бэкенд игнорирует `model`/`size`/`quality` инструмента (выдуманный слаг рисует, эхо всегда `gpt-image-2-codex`/auto/auto); журнал писал нашу подпись, а не факт.
- Files: router_mcp/adapters/codex_oauth.py, router_mcp/config.py, .env.example, AGENTS/SPEC.md, tests/test_codex_main_model.py
- Next: прод обновлён 14:07 UTC (`95f79c7`), проверочная картинка строка 22771 `ok` 48 с, в `usage_raw` `backend_image_model=gpt-image-2-codex`, `actual_size=1024x1536`, `actual_quality=medium`; следить за сменой алиаса в строках daypic после релиза Images 2.5.

## 2026-09-08 · codex image: ведущая из реестра, отказ бэкенда гасит строку (ADR-0010)
- What: адаптер codex-oauth ведёт картинку настроенной моделью, только пока её строка активна, иначе живой text-to-text строкой провайдера; 404 `model_not_found` и 400 «model is not supported» поднимают `ModelUnavailable` с подсказкой и сразу гасят строку (`RegistryService.retire_model`, колонка `retired_by`), путь картинки повторяется один раз со следующей ведущей и пишет `fallback_reason`; синк не оживляет такую строку сутки; дефолты на gpt-5.6-sol.
- Why: 2026-09-08 бэкенд снял gpt-5.5, а каталог его перечислял; три картинки agentish (21752..21754) упали с 404 про модель, которую клиент не называл, `hint: null`.
- Files: router_mcp/adapters/{codex_oauth,base}.py, registry/{service,models}.py, storage/database.py, routing/router.py, bootstrap.py, config.py, .env.example, tests/test_codex_main_model.py, tests/test_registry_sync.py, tests/test_migrations.py, docs/adr/0010-a-refusal-retires-the-row.md, AGENTS/SPEC.md
- Next: прод обновлён 07:19 UTC (`f2d7b40`): чат на gpt-5.5 дал 409 и погасил строку (21766), синк её удержал (`held: 1`), картинка нарисовалась через gpt-5.6-sol вертикальной 1024×1536 (21767); agentish и daypic смотреть на живом трафике.

## 2026-09-06 · codex image: ведущая модель по умолчанию gpt-5.5
- What: дефолт `CODEX_IMAGE_MAIN_MODEL` gpt-5.4 → gpt-5.5 в `config.py` и `.env.example`, с комментарием, почему слаг должен быть живым в каталоге.
- Why: 2026-09-05 бэкенд снял gpt-5.4 для ChatGPT-аккаунтов — каждый text-to-image через codex-oauth падал HTTP 400 (26 строк `error`, последняя удачная 20268).
- Files: router_mcp/config.py, .env.example, AGENTS/STATE.md
- Next: деплой и живой прогон «gpt-5.5 зовёт image_generation»; прод `.env` правит оператор; позже — ведущая модель из каталога.

## 2026-09-02 · провайдер `local` и модель `local/uvdoc` — выпрямление страницы
- What: адаптер `local` (функция в процессе; пул + семафор `LOCAL_MAX_CONCURRENCY=2`, дедлайн 60 с → `timeout`, `model_not_loaded`, `image_too_large`), UVDoc через ONNX (сетка 45×31 → remap полосами по оригиналу, JPEG→JPEG q92 / PNG→PNG, без EXIF), сид-строка с нулевой подтверждённой ценой и новой колонкой реестра `description`, `deploy/fetch-models.sh` с sha256, extra `.[local]`, смоук `scripts/uvdoc_smoke.py`, ADR-0009.
- Why: задачи 6–7 постановки «Выпрямление страницы»: модели нет на Replicate, а наружу к моделям ходит только router-client — модель живёт в роутере первым локальным провайдером.
- Files: router_mcp/adapters/{local,local_uvdoc}.py, domain/errors.py, registry/models.py, storage/database.py, bootstrap.py, config.py, web/api.py, mcp_server/serialize.py, web/static/js/pages/models.js, deploy/{fetch-models.sh,install.sh,deploy.sh,DEPLOY.md}, scripts/uvdoc_smoke.py, tests/test_{adapters_local,local_uvdoc,local_runs}.py, docs/adr/0009-local-provider.md, AGENTS/SPEC.md
- Fixes-on-the-fly: смоук опроверг ожидание постановки — фото без документа не возвращается «как было», модель растягивает произвольный участок (отклонение сетки 0,10); веса 31,8 МБ, а не 8. Оба факта — в описание строки и SPEC §38.
- Next: деплой на прод (`deploy.sh` скачает веса), живой прогон там; задачи 8–9 в agentish.

## 2026-08-26 · наблюдение: OpenRouter атрибуцирует приложение по домену
- What: оговорка в SPEC §36 и в подсказке MCP `chat`: app_url должен быть доменом самого приложения — OpenRouter отрезает путь и приписывает трафик регистрации домена (dzen.ru/posinus превратился в «Autoposting dzen» / dzen.ru, наш X-Title проигнорирован).
- Why: живое наблюдение оператора при настройке идентификации у posinus; с app_url=https://wildcar.org записалось правильно.
- Files: AGENTS/SPEC.md, router_mcp/mcp_server/tools.py (докстринг)
- Next: подтверждено там же: поддомены OpenRouter различает (mr. и agentish.wildcar.org — две записи), домашний шаблон — поддомен wildcar.org на приложение.

## 2026-08-26 · meta/muse-image + ручка /images у OpenRouter
- What: адаптер ходит на POST /images для строк с capability `images_api` (и по 404-подсказке чата для непомеченных); объявлен image-to-image, референсы в `input_references`; muse заведён manual-строкой, цена $0.01/картинка замером (прогон 16436), правка картинки проверена живьём (16437, computed = провайдерской сумме).
- Why: пользователь попросил добавить модель; в GET /models её нет вовсе, /chat/completions её отвергает — понадобился новый путь в адаптере.
- Files: router_mcp/adapters/openrouter.py, router_mcp/web/capabilities.py, tests/test_openrouter_images.py, AGENTS/SPEC.md (§37)
- Next: сказать agentish/positive news, что muse доступна на обе задачи; следить за cost_mismatch — ставка замерена одной картинкой дефолтного размера.

## 2026-08-26 · X-Title: транслитерация вместо процентов
- What: кириллица в app_name теперь транслитерируется в латиницу для X-Title (ru + kk буквы); проценты остались только для чужих алфавитов и для кириллицы в HTTP-Referer (URL), причём экранируются лишь не-ASCII символы — двоеточие и слэши целы.
- Why: оператор увидел на дашборде OpenRouter %D0%9F%D1%80… — провайдер печатает заголовок как есть, percent-encoding из первой версии нечитаем.
- Files: router_mcp/adapters/openrouter.py, tests/test_app_identity.py
- Next: контрольный прогон с кириллическим именем, сверить дашборд OpenRouter глазами оператора.

## 2026-08-26 · идентификация приложения в запросе, журнале и у провайдеров
- What: `app_url`/`app_name` на всех входах (MCP + web API + /runs); эффективная идентичность в `request_logs.app`, конверт `Run` несёт `app` (schema v3); журнал — колонка, фильтр подстрокой, подсказки, группировка расхода; OpenRouter получает HTTP-Referer/X-Title на каждый запрос, без идентификации — от роутера (`SELF_APP_URL=https://mr.wildcar.org`).
- Why: задача пользователя — знать, какое приложение делает запрос, фильтровать по нему и передавать идентичность провайдерам, у которых есть такой параметр.
- Files: domain/messages.py, adapters/openrouter.py, config.py, bootstrap.py, storage/database.py, routing/router.py, web/{views,api,labels}.py, mcp_server/tools.py, templates/logs.html, static/js/{pages/logs.js,pages/spend.js,components/inspector.js}, tests/test_app_identity.py, AGENTS/SPEC.md
- Fixes-on-the-fly: test_health_mcp — захардкоженная дата строк выпала из окна 720 ч, теперь штамп «сейчас».
- Next: деплой на прод (миграция `app` придёт рестартом); подсказать agentish слать app_url.

## 2026-08-16 · пиковые часы: цена, зависящая от времени суток
- What: `price_schedule` на строке реестра (окна UTC + множитель, базовая ставка — внепиковая); `priced_at(момент)` читают учёт (по старту прогона), прикидка и лестница подмены; множитель едет в конверте и таймлайне; поля в консоли и пометка ×2 в таблице; цены DeepSeek v4-flash/v4-pro заведены по объявлению.
- Why: DeepSeek с 16:00 UTC 2026-08-16 берёт вдвое больше в 01:00–04:00 и 06:00–10:00 — одно число на ставку врало бы либо 17 часов в сутки, либо 7.
- Files: registry/models.py, storage/database.py, accounting/cost.py, routing/router.py, web/{api,views}.py, mcp_server/serialize.py, web/static/js/pages/models.js, tests/test_price_schedule.py, tests/js/{run-pages.mjs,fixtures/models.json}, AGENTS/SPEC.md
- Next: деплой и те же цены на прод через PATCH; решить, не устарели ли вдвое `deepseek-chat`/`deepseek-reasoner`.

## 2026-08-11 · модели картинок для agentish: 11 строк Replicate + 3 фикса
- What: заведены manual-строки §5.2–§5.6 (фон/апскейлы/инпейнт/face-swap/редакторы) с ценами page; синк не депрекирует manual; array-входы image_input; dropped_params → ignored_params; список моделей = GET /registry/models (контракт запинен тестом).
- Why: agentish ждал строк реестра для удаления фона/апскейла и списка моделей под выбор пользователя.
- Files: registry/service.py, adapters/replicate.py, routing/router.py, tests×3, AGENTS/SPEC.md
- Next: easel мёртв — face-swap через cdingram (одно лицо); real-esrgan не берёт 2048px (кап ~1440p) — сказать agentish про даунскейл; nano-banana-2 русский понимает — перевод можно снимать.

## 2026-08-11 · issue #5: output_format у обоих TTS-адаптеров
- What: параметр output_format в elevenlabs (проброс строки, алиасы mp3/opus) и yandex (префикс → контейнер MP3/OGG_OPUS/WAV); mime вложения по формату; дефолты не изменились (ogg/opus).
- Why: Safari iOS 16 не играет ogg/opus — agentish перекодировал через ffmpeg; он уже шлёт mp3_44100_128, теперь роутер отдаёт mp3 сам.
- Files: router_mcp/adapters/elevenlabs.py, router_mcp/adapters/yandex.py, тесты обоих
- Next: закрыть #5, agentish может убрать ffmpeg из деплоя.

## 2026-08-11 · дефолт TTS — SpeechKit v3
- What: DEFAULT_TTS_MODEL=speechkit-tts-v3 в dev/.env.example/прод; рестарт, живая проверка: без хинтов speechkit computed, provider=elevenlabs даёт flash (дешёвый ярус), multilingual — по model_id.
- Why: оператор: SpeechKit читает русский лучше (числительные) и дешевле ElevenLabs при любой длине.
- Files: .env.example (+ .env dev и прод вне git)
- Next: понаблюдать расходы в /usage; при жалобах на flash под provider-хинтом — обсудить per-provider дефолт.

## 2026-08-11 · SpeechKit: v1 → v3, роли голосов, честный поблочный учёт
- What: адаптер переписан на utteranceSynthesis (hints voice/role/speed, unsafeMode, сборка чанков); сид speechkit-tts-v3 с ценой $0.0000053311/симв., v1 депрекирован; usage.characters округляется до блока 250; docs/speechkit-voices.md из клиппинга.
- Why: решение оператора — только v3, без выбора версий: роли и новые голоса (saule/zhanar для kk), дешевле ElevenLabs при любой длине.
- Files: router_mcp/adapters/yandex.py, bootstrap.py, web/capabilities.py, tests/test_adapters_yandex.py, docs/speechkit-voices.md
- Next: деплой, депрекация v1 на проде, живой прогон ru+role и kk.

## 2026-08-11 · цена SpeechKit вбита со страницы тарифов
- What: yandex/speechkit-tts-v1 — $0.000011/символ (API v1 $10.99999824/1М без НДС, страница даёт цену в USD сама), tier=cheap; прод через PATCH, dev досеян вместе со строкой провайдера (FK требует provider до модели).
- Why: оператор принёс клиппинг тарифов (сайт за капчей); прогоны SpeechKit теперь computed, а не unpriced.
- Files: — (данные реестров dev и прод)
- Next: при переходе на TTS API v3 пересчитать — там тариф за запрос (250 символов = единица).

## 2026-08-11 · прод: DEFAULT_TTS_MODEL в .env, flash восстановлен
- What: оператор вписал DEFAULT_TTS_MODEL и поправил устаревший ELEVENLABS_TTS_MODEL; рестарт, bulk restore flash, живая проверка: без хинтов multilingual, по model_id — flash, обе с computed-ценой.
- Why: финал включения выбора движков — дефолт держится настройкой, flash доступен явным выбором.
- Files: — (только .env на проде и данные реестра)
- Next: у /api/tts нет поля tier — добавить при надобности; SpeechKit unpriced до появления тарифа.

## 2026-08-11 · голоса и движки TTS — через API, дефолт — через настройку
- What: voice у ElevenLabs принимает имя или id (кэш резолва); оба движка — активные строки (flash cheap 0.00018, multilingual expensive 0.00036 $/символ, происхождение page); DEFAULT_*_MODEL теперь побеждает скан при запросе без хинтов.
- Why: выбор голоса/движка per-request вместо зашивки в настройках; дефолт группы держится настройкой, а не алфавитом model_id.
- Files: routing/router.py, adapters/elevenlabs.py, bootstrap.py, tests/test_task_routing.py, tests/test_adapters_elevenlabs.py, AGENTS/SPEC.md
- Next: прод — DEFAULT_TTS_MODEL в .env (оператор), затем restore flash + цены; SpeechKit unpriced.

## 2026-08-11 · SpeechKit включён на проде, ru+kk живьём
- What: ключ (роль ai.editor) в прод-.env, рестарт, enabled=true через PATCH; живые прогоны /api/tts: marina/ru-RU и amira/kk-KK, 146–363 мс. Только реестр и .env на проде, кода не трогали.
- Why: проверка роли ключа + обещанный живой прогон; A/B-страница получила колонку SpeechKit и казахскую карточку.
- Files: — (код не менялся; данные реестра на проде)
- Next: вбить ставку за символ SpeechKit (страница цен), сверить голоса с клиппингом оператора, вписать ключ в dev-.env.

## 2026-08-11 · провайдер Yandex SpeechKit (TTS v1)
- What: адаптер yandex.py (tts:synthesize, Api-Key, oggopus, ru/kk/en/uz/de/he), сид yandex/speechkit-tts-v1, параметр emotion в капабилити, ключи YANDEX_* в конфиге.
- Why: пробуем SpeechKit ради русских ударений и казахского; ElevenLabs остаётся дефолтом (сортировка по model_id при равных ценах).
- Files: router_mcp/adapters/yandex.py, bootstrap.py, config.py, web/capabilities.py, tests/test_adapters_yandex.py
- Next: вписать YANDEX_API_KEY (dev и прод), включить провайдера, живой прогон + сверка голосов с доками.

## 2026-08-11 · TTS: flash → multilingual v2
- What: ElevenLabs TTS переключён на `eleven_multilingual_v2` (config.py, адаптер, .env, .env.example); flash-строка депрекирована в реестрах dev и прод с `replaced_by`.
- Why: качество русской озвучки — flash оптимизирован под латентность; собран A/B на 9 фразах-ловушках для сверки ушами. `language_code` у multilingual_v2 API принимает вопреки докам.
- Files: router_mcp/config.py, router_mcp/adapters/elevenlabs.py, .env.example, AGENTS/STATE.md
- Next: вбить ставку за символ (кредиты ×2 против flash), оценить A/B ушами.

## 2026-08-09 · у всех моделей Replicate появилась цена
- What: flux-schnell 0.003 за картинку ($3 за 1000), flux-kontext-pro 0.04 за картинку, musicgen 0.0014 $/с ($0.065 / 47 с, A100 80GB), примерочная 0.0014 $/с — происхождение `page`, арифметика в `price_source`. Только данные реестра на проде, кода не трогали.
- Why: API Replicate цен не публикует, строки приходили с `price_source_kind=unknown`, и расход по провайдеру в отчётах был занижен и помечен нижней границей.
- Files: — (PATCH `/api/v1/registry/models/replicate/*` на проде)
- Verified: сухие прогоны всех четырёх дают `computed` с правильной единицей; `compute_cost` на реальных цифрах — 0.003 за картинку, 0.04 за картинку, $0.0225 за прогон 10575, $0.0658 за 47 с musicgen. Ставка A100 сошлась по двум независимым моделям (0.0013830 и 0.0014118). «Обзор»: моделей без цены 14 -> 11, все оставшиеся не Replicate.
- Next: исторические строки журнала пересчитать нельзя — сумма фиксируется при записи.

## 2026-08-09 · сухой прогон и журнал больше не расходятся в цене
- What: правило «своя ставка группы, иначе секунды расчёта» вынесено в `accounting.cost.billing_unit` и применяется и в `compute_cost`, и в `_estimate`; оценка для такой модели называет ставку и говорит, что длительность прогона заранее неизвестна.
- Why: `POST /plan` для группы `image` смотрел только `image_price`, поэтому примерочная на Replicate со ставкой за секунду расчёта в сухом прогоне читалась как «ставки нет», а в журнале считалась нормально — экран противоречил исходу.
- Files: router_mcp/accounting/cost.py, router_mcp/routing/router.py, AGENTS/SPEC.md, tests/test_plan.py
- Verified: pytest 397 прошёл, node-харнесс зелёный; на проде оценка примерочной стала $0.0014 за секунду расчёта вместо «ставки нет».
- Next: —

## 2026-08-09 · роли вложений в форме «Прогон»
- What: после выбора файлов форма рисует строку на файл (имя + роль), но только когда файлов больше одного и задача берёт картинку; предлагаются роли из `input_map` закреплённой модели (`/registry/tree` отдаёт их на варианте), первый файл предугадан как `image`; слова живут в `web/labels.ATTACHMENT_ROLES` и прибиты тестом к словарю домена, карточка модели читает оттуда же.
- Why: браузер отдаёт плоский список, а список умеет только порядок — примерочную из консоли было не запустить, только через API.
- Files: router_mcp/web/labels.py, router_mcp/web/api.py, router_mcp/web/templates/run.html, router_mcp/web/static/js/pages/run.js, router_mcp/web/static/js/pages/models.js, router_mcp/web/static/app.css, tests/*
- Verified: pytest 395 прошёл, node-харнесс зелёный; на проде заведена примерочная `cuuupid/idm-vton` (в `REPLICATE_MODELS`, `input_map` и `extra_params` через PATCH) и прогнана на двух картинках — строка 10575, predict_time 16 с: текст без prompt-свойства не уронил прогон (задача 1), человек и одежда сели на свои входы (задача 2), `category`/`garment_des`/`steps` ушли в модель с пустым `ignored_params` (задача 3).
- Next: ставка примерочной вбита следом (0.0014 $/с — A100 80GB, $0.024 за прогон / типично 17 с со страницы модели, происхождение `page`), а найденное попутно расхождение оценки и журнала починено отдельной записью ниже.

## 2026-08-09 · свои параметры модели и громкий отказ без публичной выдачи
- What: у строки реестра появился `extra_params` — список имён, который складывается с `SUPPORTED_PARAMS` адаптера только для этой модели (значение по-прежнему проверяется по схеме, в `ignored_params` не попадает, поле рисуется формой из `/registry/tree`); адаптер объявляет `inline_file_limit_bytes`, и незаданные `PUBLIC_BLOB_BASE_URL`/`PUBLIC_BLOB_SIGNING_KEY` теперь видны в `/capabilities`, `/health/summary` и `/plan`.
- Why: задачи 3 и 4 от ИИшной: апскейлер нельзя было завести без правки адаптера, а без публичной выдачи молча падал любой запрос с фотографией — сообщение адаптера появлялось только на первом настоящем прогоне, когда ключ и модель уже оплачены.
- Files: router_mcp/registry/models.py, router_mcp/storage/database.py, router_mcp/adapters/base.py, router_mcp/adapters/replicate.py, router_mcp/routing/router.py, router_mcp/web/api.py, router_mcp/web/public_blobs.py, router_mcp/web/health.py, router_mcp/web/capabilities.py, router_mcp/web/static/js/*, deploy/DEPLOY.md, .env.example, tests/*
- Verified: pytest 393 прошёл, node-харнесс зелёный; на проде обе переменные заданы давно (`blob.wildcar.org`), правки конфигурации не потребовалось — в dev-`.env` их нет, и предупреждение там сработает по делу.
- Next: —

## 2026-08-09 · роли вложений и `image-to-image` без промпта
- What: у `image-to-image` текст стал необязательным, а модель без prompt-свойства кладёт лишний текст в `ignored_params` вместо отказа (задача, которой текст обязателен, отказывает как раньше); у вложения появилась роль (`image`/`mask`/`face`/`garment`/`reference`/`style`), строка реестра — карта `input_map`, роли привязываются раньше позиционных, нераспознанная роль это ошибка с перечнем входов модели.
- Why: задачи 1 и 2 от ИИшной: удаление фона и апскейл были недоступны с обеих сторон, а примерочная, замена лица и инпейнт получали картинки по порядку кортежа, то есть какая из двух фотографий одежда решалось подбрасыванием монеты; маску больше 256 КБ доставить было нечем.
- Files: router_mcp/domain/task.py, router_mcp/domain/messages.py, router_mcp/adapters/replicate.py, router_mcp/registry/models.py, router_mcp/storage/database.py, router_mcp/web/api.py, router_mcp/routing/router.py, router_mcp/web/views.py, router_mcp/mcp_server/serialize.py, router_mcp/web/static/js/pages/models.js, tests/*
- Verified: pytest 375 прошёл, node-харнесс зелёный; живого прогона с двумя картинками не было — на проде нет такой модели.
- Next: завести на проде примерочную или инпейнт, заполнить `input_map` и прогнать две картинки; форма «Прогон» роли пока не отправляет.

## 2026-08-09 · codex-oauth принимает запрос из одних `messages`
- What: адаптер codex-oauth больше не требует `text` — последний пользовательский ход поднимается из истории в содержимое запроса `/responses`, остальное остаётся историей; с `text` поведение прежнее.
- Why: контракт `chat` разрешает «либо `text`, либо `messages`», deepseek так и отвечает, а codex-oauth падал с «Request carries neither text nor an image»; на этом сломалась «Картина дня» posinus, переведённая на gpt-5.5 с веб-поиском.
- Files: router_mcp/adapters/codex_oauth.py, tests/test_adapters_parse.py
- Verified: pytest весь зелёный (358); живьём — вызов posinus daypic на gpt-5.5 (medium, поиск) после выката.
- Next: —

---

## 2026-08-09 · web_search у codex-oauth и обоих CLI-движков
- What: тот же нормализованный `params.web_search` теперь читают codex-oauth (`tools: [{"type": "web_search"}]` в /responses, режим `server_tool`, шаги `web_search_call` в таймлайне), codex-cli (`-c tools.web_search=true`) и claude-cli (`--allowedTools WebSearch`); лесенки нет — либо работает, либо падает вслух.
- Why: пользователь попросил прокинуть параметр во все движки, где поиск есть; у OpenRouter он уже был.
- Files: router_mcp/adapters/{codex_oauth,codex_cli,claude_cli}.py, tests/test_web_search.py, AGENTS/SPEC.md
- Verified: живьём все три — codex-oauth и codex-cli на dev (строки 1 и 3), claude-cli на проде после выката (строка 10423: «инструмент: WebSearch» в таймлайне, флаг в request_json, стоимость provider_notional); `codex exec --search` не существует — exit 2, заменено конфиг-ключом; dev-логин claude у кипера протух (401) — к обвязке отношения не имеет.
- Next: —

---

## 2026-08-09 · Разделение разрядов у счётчиков токенов
- What: `format.count()` — единый локализованный счётчик (ru-RU, 12 345); четыре колонки токенов журнала, разбивка «Расхода» и сводка инспектора считают разряды через него.
- Why: пользователь: «цифры в запросах сделай разделение разрядов» — пятизначные счётчики токенов без группировки не читаются.
- Files: router_mcp/web/static/js/{core/format.js,pages/{logs,spend}.js}, tests/js/run-pages.mjs
- Verified: node-харнесс зелёный («1 200» с неразрывным пробелом в ячейке), pytest страниц зелёный.
- Next: —

---

## 2026-08-09 · Сид acceptance-тестов гнил на таймере — даты стали относительными
- What: литеральные `created_at` в сиде (`2026-07-26…`) заменены на `_stamp(minutes_ago)` от текущего момента.
- Why: таблица MCP-клиентов читает последние 24 часа — `test_mcp_tab_lists_tools_with_schemas` падал со следующего дня после написания; вкладка «Расход» (период 30 дней) сгнила бы к 25.08.
- Files: tests/test_acceptance.py
- Verified: acceptance 15/15, полный pytest 352 прошло.
- Next: —

---

## 2026-08-09 · Обрезанный JSON отдаёт слова; календарь виден в тёмной теме
- What: ячейка «Запрос» достаёт последнюю user-реплику регуляркой из битого JSON (`salvagedText`), когда история длиннее 4000 символов и `JSON.parse` падает на срезанном хвосте; `input[type=date]` получил `color-scheme: dark`.
- Why: после починки кэша пользователь показал строки, где в «Запросе» так и стоял `[{"role": …` — это ровно длинные истории, срезанные лимитом колонки; значок календаря рисовался чёрным по чёрному.
- Files: router_mcp/web/static/{js/pages/logs.js,app.css}, tests/js/{fixtures/logs.json,run-pages.mjs}
- Verified: node-харнесс зелёный, включая новую строку с историей, срезанной посреди сообщения.
- Next: —

---

## 2026-08-09 · Кэш статики пережил деплой — ?v= не менялся никогда
- What: версия статики несёт штамп старта процесса (`pages.STATIC_VERSION`), `/static` отвечает `Cache-Control: no-cache` (ревалидация — 304, не перекачка; чинит и незверсованные относительные import'ы); кнопки листания дня — в горизонтальном `.day-nav`.
- Why: первый взгляд на прод после выката журнала — шаблон новый, logs.js из кэша: 11 старых ячеек под 15 новых заголовков, день не работает; `?v=` — это `__version__`, а он 0.1.0 навсегда.
- Files: router_mcp/{web/pages.py,app.py,web/templates/logs.html,web/static/app.css}
- Verified: прод — `?v=0.1.0.1786293474`, `cache-control: no-cache` на /static, day-nav в разметке; node-харнесс и pytest страниц зелёные.
- Next: —

---

## 2026-08-09 · Журнал по списку пользователя; свёртка добирает мусор реестра
- What: свёртка удаляет снятые строки без единого упоминания (`PruneReport.deleted`); журнал — поиск пользователя подстрокой с подсказками (`GET /logs/suggest`), фильтры поставщик/модель/день (◀ ▶ по дням), колонка «Поставщик» перед моделью, токены четырьмя колонками Промпт/Кэш/Ответ/Рассужд. (та же разбивка в «Расходе» при живом итоге), «Запрос» — текст в ячейке, JSON в тултипе.
- Why: снятые OpenRouter-строки засоряли список и «сворачивать нечего» врало; фильтр по метке требовал точного совпадения; единая колонка токенов прятала, за какой вид ушли деньги; в «Запросе» стоял JSON вместо слов.
- Files: router_mcp/{registry/service.py,storage/database.py,web/api.py,web/templates/logs.html,web/static/js/pages/{logs,spend,models}.js}, tests/{test_api_filters,test_registry_sync}.py, tests/js/{dom-stub,run-pages}.mjs, AGENTS/SPEC.md
- Verified: pytest 351 прошло (давний test_mcp_tab_lists_tools_with_schemas падает и на чистом HEAD, вынесен отдельной задачей); node-харнесс зелёный, стаб-DOM научился тексту между тегами ради проверок заголовков.
- Next: прогнать свёртку OpenRouter на проде — снятые 363 строки без запросов должны уйти из списков насовсем.

---

## 2026-08-08 · Сверка с суммой поставщика — расхождение называет себя само
- What: `request_logs.provider_cost_usd` (из `usage.cost` OpenRouter; миграция поднимает его из JSON у старых строк); фильтр `cost_mismatch` (>2% и >$0.0001, кроме provider/notional/amortized); в журнале метка `≠`, в инспекторе сумма поставщика рядом с расчётной, на «Обзоре» счётчик за неделю.
- Why: обе дыры в ставках (цена поиска, кэш-ставки) проявлялись одинаково — расчёт врозь с суммой провайдера — и обнаруживались только ручной сверкой; теперь это строка в списке дел.
- Files: router_mcp/{storage/database.py,routing/router.py,web/{api,views,health}.py,web/templates/logs.html,web/static/js/{pages/logs.js,components/inspector.js}}, tests/{test_cost_reconciliation,test_migrations,test_web_search}.py, AGENTS/SPEC.md
- Verified: pytest 346 прошло, node-харнесс зелёный; на проде после выката фильтр должен показать строки 10234 и 10242 (обе — вчерашние находки), 10246 — тихая.
- Next: DeepSeek per-request суммы не даёт (только баланс аккаунта) — сверка там остаётся точной арифметикой по каталожным ставкам.

---

## 2026-08-08 · Цена веб-поиска в реестре и в расходе
- What: колонка `web_search_price` (USD за один поиск, из каталожного `pricing.web_search`, синк и ручная правка как у остальных ставок); адаптер кладёт `server_tool_use_details.web_search_requests` в `Usage.web_searches`; расход получает слагаемое «веб-поиск», без ставки — весь итог `estimated`.
- Why: прод-прогон 10234 — провайдер списал $0.028, реестр насчитал $0.011: два поиска по $0.01 не входили в токенные ставки, расход по поисковым запросам занижался.
- Files: router_mcp/{registry/models.py,storage/database.py,adapters/openrouter.py,domain/messages.py,accounting/cost.py,registry/service.py,web/api.py,mcp_server/serialize.py}, tests/{test_accounting,test_web_search,test_adapters_parse}.py, AGENTS/SPEC.md
- Verified: pytest 339 прошло; прод, строка 10242 — сначала `estimated` $0.0172 против $0.0147 провайдера, причина ниже; после кэш-ставок арифметика сходится с суммой провайдера копейка в копейку.
- Fixes-on-the-fly: каталожные `input_cache_read/input_cache_write` никогда не разбирались — кэшированные токены шли по полной ставке промпта «допущением»; теперь обе кэш-ставки берутся из каталога.
- Next: плагинный режим оплачивается за результат и счётчика не сообщает — там полной цифрой остаётся сумма от провайдера.

---

## 2026-08-08 · Модель без tools уводит поиск на плагин (найдено живой проверкой)
- What: первая ступенька лесенки web_search дополнительно падает на 404 «No endpoints found that support tool use» — плагин ничего не требует от модели; остальные ProviderError по-прежнему наружу (снятая модель не гоняется по плагину).
- Why: живая проверка на dev с реальным ключом: gpt-5.4-mini → `server_tool` (ссылка на источник, $0.025), а ui-tars-1.5-7b умирал целиком вместо деградации — самый частый практический случай плагина.
- Files: router_mcp/adapters/openrouter.py, tests/test_web_search.py, AGENTS/SPEC.md
- Verified: живьём — ui-tars теперь `plugin`, в таймлайне обе ступеньки; pytest 334 прошло (давний test_mcp_tab_lists_tools_with_schemas падает и на чистом HEAD).
- Next: выкат на прод (`deploy/deploy.sh` требует sudo — запуск за оператором) и контрольный `chat` с `web_search=true` там.

---

## 2026-08-08 · Нормализованный `web_search` у OpenRouter
- What: булев `params.web_search` (текстовые задачи); внутри адаптера лесенка «серверный инструмент → плагин web → без поиска», ступенька только на `ProviderUnavailable`; 401 и отказ модели не маскируются. Флаг — в `request_json.params`, фактический режим — в таймлайне и в `web_search_mode` ответа `chat`; в консоли чекбокс (тип `boolean`).
- Why: боту нужен веб-поиск, а OpenRouter-специфика (словарь tools/plugins) не должна возвращаться в клиентов MCP — нормализованный флаг оставляет место другим поставщикам.
- Files: router_mcp/adapters/openrouter.py, router_mcp/web/capabilities.py, router_mcp/web/static/js/pages/run.js, router_mcp/mcp_server/tools.py, tests/test_web_search.py, tests/js/{run-pages.mjs,fixtures/capabilities.json}, AGENTS/SPEC.md
- Verified: pytest — 332 прошло (падает только давний `test_mcp_tab_lists_tools_with_schemas`, он падал и на чистом HEAD); node-харнесс зелёный, чекбокс рисуется. Живого запроса с ключом не было.
- Next: живая проверка на проде: `chat` с `web_search=true` через модель с поддержкой поиска, глазами посмотреть таймлайн.

---

## 2026-07-30 · Выбранная в каскаде модель доезжает до model_id
- What: семья с единственным вариантом заполняет `model_id` сама; id, подставленный каскадом, помечается и очищается при уходе с выбора, набранный руками — не трогается.
- Why: скриншот пользователя — «Выбрать самому», модель gpt-5.6-sol выбрана, а запрос ушёл с `model_id: null` и одной подсказкой поставщика, ответила gpt-5.4. `model_id` заполнялся только из «Варианта», а у codex/anthropic вариант всегда один («базовая») и его надо было ткнуть отдельно.
- Files: router_mcp/web/static/js/pages/run.js, tests/js/run-pages.mjs
- Verified: node-харнесс — выбор deepseek-v4-flash заполняет id, уход с выбора очищает; Playwright зелёный.
- Next: хвосты прежние — ставки Replicate, непроцененные seed-строки.

---

## 2026-07-30 · `ultra` — режим CLI, а не значение `reasoning.effort`
- What: разбор каталога codex-oauth фильтрует уровни рассуждения по тому, что реально принимает `/responses` (`none…max`, его собственный 400 их перечисляет); каталожный `ultra` («максимум рассуждения с автоделегированием») в форму больше не попадает.
- Why: живая проверка после деплоя ADR-0008 — запрос к `gpt-5.6-sol` с `reasoning_effort=ultra` вернул тот же `HTTP 400 invalid_value`, от которого всё началось (prod log #8664): каталог говорит от имени CLI, а не API.
- Files: router_mcp/adapters/codex_oauth.py, router_mcp/web/capabilities.py, tests/test_adapters_parse.py, docs/adr/0008-*.md
- Verified: prod после выката — `refresh?provider=codex-oauth` переписал возможности, `gpt-5.6-sol` с `max` ответил, дерево отдаёт уровни без `ultra`.
- Next: хвосты прежние — ставки Replicate, непроцененные seed-строки.

---

## 2026-07-30 · Синхронизация не воскрешает свёрнутое (найдено на проде)
- What: в браузном каталоге синхронизация обновляет только активные строки: снятую свёрткой не оживляет, дорога назад — явное принятие. Правка в одну строку в `_sync_one` плюс регрессионный тест.
- Why: живая проверка на проде. Свёртка сняла 363 строки OpenRouter, следующий же принудительный `refresh` вернул все: «замечен у поставщика — активен» осмысленно для зеркала и бессмысленно для рынка, который перечисляет всё и всегда.
- Files: router_mcp/registry/service.py, tests/test_registry_sync.py, docs/adr/0008-*.md, AGENTS/SPEC.md
- Verified: prod. Повторная свёртка после деплоя, затем `refresh?provider=openrouter`: seen=367, updated=4, offered=363, активных осталось 4.
- Next: хвосты прежние — ставки Replicate, непроцененные seed-строки.

---

## 2026-07-30 · Каталог спрашивают, а храним тот, который ответил (ADR-0008)
- What: подпись «— по умолчанию —» больше не уезжает в API значением параметра (`<option>` без `value` берёт значением свою подпись — отсюда `HTTP 400 Invalid value` на `reasoning.effort` у Codex). У codex-oauth появился каталог: `GET {CODEX_BASE_URL}/models?client_version=` отдаёт шесть текстовых моделей вместо одной засеянной и уровни рассуждения по каждой (пятёрка до `xhigh`, gpt-5.6 до `ultra`) — они хранятся возможностями и сужают список в форме, когда модель выбрана. `registry_models.confirmed_at` ставится успешной отправкой и заполняется из журнала миграцией. `catalog_scope='browse'` у OpenRouter: синхронизация обновляет известные строки и не вставляет новых; живой список, принятие и свёртка неподтверждённых доступны ручками и блоком «Спросить поставщика» на «Моделях».
- Why: две правки пользователя. Фраза-заглушка ломала каждый запрос с глубиной рассуждения, а реестр одновременно хранил лишнее (424 строки OpenRouter, использовано 5, и все 424 участвовали в автовыборе по цене) и недостаточное (у codex-oauth две строки, написанные руками).
- Files: router_mcp/{adapters/{base,openrouter,codex_oauth}.py, registry/{models,service}.py, storage/database.py, routing/router.py, web/{api,capabilities}.py, web/templates/models.html, web/static/js/pages/{models,run}.js, config.py, bootstrap.py, mcp_server/serialize.py}, .env.example, tests/{test_adapters_parse,test_registry_sync,test_registry_patch,test_fallback,test_migrations}.py, tests/js/run-pages.mjs, docs/adr/0008-*.md, AGENTS/SPEC.md
- Verified: dev, живьём. Каталог codex-oauth отвечает семью строками; `gpt-5.6-sol` с `reasoning_effort=xhigh` ответил «Астана», строка реестра получила `confirmed_at`, расход записан `unpriced`. Синхронизация OpenRouter на чистой базе: `seen=367, added=0, offered=367`. `pytest` 316 прошло, падает только `test_mcp_tab_lists_tools_with_schemas` — он падал и до правок.
- Next: деплой на прод и там же свёртка каталога OpenRouter до использованных (сначала `dry_run=true` глазами).

---

## 2026-07-26 · Деплой на прод, `blob.wildcar.org` и четыре дефекта живой проверки
- What: восемь волн выкачены на прод (`f8a94a2`). Миграция прошла на первом перезапуске: 8293 строки журнала получили `task`, колонки денег вышли байт в байт против резервной копии, сумма расхода не изменилась ($6.541389). Синхронизация каталога вылечила разметку OpenRouter — рисующих моделей 13 вместо 183, 172 vision-модели уехали в `text-to-text,image-to-text`. Поднят второй хост `blob.wildcar.org` (свой серверный блок в nginx, сертификат Let's Encrypt, редирект с 80), в прод `.env` добавлены `REPLICATE_MODELS`, `PUBLIC_BLOB_BASE_URL`, `PUBLIC_BLOB_SIGNING_KEY`.
- Why: пользователь попросил развернуть и настроить домен для передачи файлов провайдеру.
- Files: /opt/model-router-mcp (деплой), /etc/nginx/sites-available/model-router, /opt/model-router-mcp/.env, router_mcp/{web/api.py,routing/router.py,adapters/{openrouter,claude_api}.py}, deploy/nginx-model-router.conf, tests/{test_public_blobs,test_task_routing,test_adapters_parse}.py
- Fixes-on-the-fly: живая проверка нашла четыре дефекта, все закрыты и выкачены. Подписанная ссылка отдавалась с двумя противоречащими `Cache-Control` (приложение говорило `immutable`, nginx дописывал `no-store`). Запросные вложения сохранялись только первое и заново для уже лежащего в хранилище файла — прогон по трём моделям писал три лишние копии; правку «сохранять все» я записал в волне D в сообщение коммита, но не в код. Картинка не доезжала до OpenRouter и Anthropic: `image-to-text` был объявлен, а сборщик сообщений вложения не читал, и модель отвечала «Пришлите изображение». Сухой прогон говорил «не поддерживает модальность image» вместо «не умеет image-to-image».
- Verified: `flux-schnell` #8294 и `flux-kontext-pro` #8295 (исходник Replicate забрал снаружи по подписанной ссылке, видно в логе nginx с внешнего адреса), vision #8297 ответил «Утка», отказы #8298-8299 и три отказа проверки подписи. Строки 8294-8299 под `*-deploy-check` мои, не трафик.

## 2026-07-26 · Задача как ось, отдельная от группы тарификации (ADR-0006, ADR-0007)
- What: `domain/task.py` вводит `Media` и `Task` (словарь HuggingFace `pipeline_tag`) с подписью на каждую задачу; `Modality` остаётся группой тарификации и получает `audio` и `video`. Колонки `registry_models.tasks` и `request_logs.task` приезжают миграцией с обратным заполнением, `modality` не трогается. Все девять адаптеров объявляют `supported_tasks`, `SUPPORTED_PARAMS` ключуется задачей. codex-oauth научился тексту и vision через тот же `/responses` (модуль переименован в `codex_oauth.py`, засеяны обе модели), `image-to-image` он по-прежнему не умеет и честно отказывает. Новый провайдер Replicate: асинхронные предсказания, скачивание результатов в blob-store, оплата за секунду расчёта (`compute_price_per_second`), каталог по allowlist, входные файлы по подписанной ссылке (`web/public_blobs.py`). Восемь волн, каждая с зелёным прогоном.
- Why: одна пятизначная `Modality` тянула шесть ролей, и по ней нельзя было выразить «умеет нарисовать, но не умеет поправить» — с этого начался разговор про codex-oauth. Replicate это тот провайдер, у которого задача является свойством модели, а не поставщика.
- Files: router_mcp/domain/{task,modality,messages}.py, adapters/{base,replicate,codex_oauth,openrouter,deepseek,claude_api,claude_cli,codex_cli,deepgram,elevenlabs}.py, registry/{models,service}.py, storage/database.py, routing/router.py, accounting/cost.py, mcp_server/{tools,serialize}.py, web/{api,capabilities,labels,views,runs,public_blobs}.py, web/templates/{run,logs}.html, web/static/js/**, config.py, bootstrap.py, deploy/nginx-model-router.conf, .env.example, tests/{test_taxonomy,test_migrations,test_task_routing,test_task_api,test_adapters_replicate,test_public_blobs}.py + обновлённые, docs/adr/000{6,7}-*.md, AGENTS/SPEC.md
- Fixes-on-the-fly: `openrouter._extract_tasks` перестал помечать vision-модели как рисующие (они попадали в кандидаты `generate_image` с нулевой `image_price`); лестница подстановок сортируется по ставке своей группы, а не по сумме токенных, которая ноль у четырёх групп из пяти; строка с подтверждённой ставкой для одной группы больше не выдаёт уверенный ноль для другой; тесты ходили в живой ChatGPT, потому что `CODEX_AUTH_PATH` не чистился (это путь, а не ключ); форма прогона без выбранного поставщика показывает объединение параметров вместо пустого пересечения.
- Next: деплой на прод волнами, затем ставки за секунду расчёта для трёх моделей Replicate и DNS с сертификатом на `blob.wildcar.org`.

## 2026-07-26 · The entry says what was asked, not only what came back
- What: `request_logs.request_json` (migration, one column) stores a snapshot of the request when the row is opened — text and message history (cut at 4000 chars / 50 messages, truncation stated), params, the caller's model/tier/provider hint, the fallback policy, attachment metadata, idempotency key, batch; the `Run` envelope carries it as `request` from both constructors, the inspector gained a «Запрос» tab (prompt, roles, attachment player or download, «как спросили», params) and the JSON tab now has a block per side, as §10.4 of the concept always specified.
- Why: user feedback — the log detail had four tabs about the answer and nothing about the question, so «почему ответ такой» had to be guessed. A snapshot rather than a re-derivation: the registry, defaults and policy move, and a request rebuilt from today's settings is a different request.
- Files: router_mcp/storage/database.py, routing/router.py, web/views.py, web/static/js/components/inspector.js, web/static/app.css, tests/{test_web_views.py,js/run-pages.mjs,js/fixtures/{run-ok,log-detail}.json}, AGENTS/SPEC.md, docs/UI_CONCEPT_v2.md
- Fixes-on-the-fly: envelope `SCHEMA_VERSION` bumped to 2 (nothing validates it yet, but the field is documented as tracking the shape).
- Deployed: prod at `2dc723a` (2026-07-26 15:45 UTC). `request_json` arrived by migration on the first restart (43 columns); rows 8221-8223 under `request-tab-check` are mine — a `ModelRetired` failure that never reached a provider still carries its request, a `ResponseTruncated` one round-trips the message history, and the ok run (#8223, $0.0000161 on deepseek-v4-flash) carries params and the history. Entry #8218 from before the change shows its `request_text` and nulls, as designed.
- Next: nothing pending on this; retention numbers and the unpriced seed rows are still the open items.

## 2026-07-26 · Console wave 3: a run is a thing with an id, a timeline and a stop button
- What: in-process run registry (`POST/GET/DELETE /api/v1/runs`, 202 + polling, `client_request_id` idempotency checked in memory then against the log, `batch_id`, concurrency capped at three); the log row is opened when a run starts and closed when it ends, with `interrupted` recovery on restart and `cancelled` as an outcome carrying `cost_unknown`; CLI stdout read line by line into timeline steps through a ContextVar sink (`domain/progress.py`), claude switched to `--output-format stream-json` with its cache tokens normalized; `plan_json` stored for successful runs (capped, truncation stated); «Прогон» polls with a clock and «Прервать», gains the multi-model mode (chips, N runs per batch, a row each, confirmation above three); attachments by reference via `POST /api/v1/blobs`, which also gives «Повторить распознавание» in the log; retention policy, preview, purge, orphan collection and a nightly sweep, all inert until configured.
- Why: Wave 3 of `docs/UI_CONCEPT_v2.md`. A five-minute CLI run was invisible until it ended, could not be stopped, and left «выполняется» forever if the service restarted; nothing on disk was ever deleted.
- Files: router_mcp/{app,bootstrap,config}.py, domain/{progress,messages}.py, routing/router.py, storage/database.py, blobs/store.py, adapters/{_subprocess,codex_cli,claude_cli}.py, web/{runs,retention,api,views}.py, web/templates/{run,logs,overview}.html, web/static/{app.css,js/core/runs.js,js/pages/{run,logs,overview}.js}, tests/{test_runs,test_runs_api,test_cli,test_acceptance,test_fallback,test_registry_patch}.py, tests/js/*
- Fixes-on-the-fly: the cache-rate test added the session before left a deepseek row in the session-scoped database and broke the test that asserts deepseek contributes nothing without a key — it cleans up after itself now; `_terminate` closes the subprocess pipes so a cancelled run does not warn about a closed event loop.
- Deployed: prod at `d05b915` (2026-07-26 14:56 UTC). Verified there — migration added `batch_id`, claude's `run_cli` parses the stream-json output with cache tokens normalized (12354 = 2 + 7669 + 4683), and a run caught by a restart came back `interrupted` with `cost_unknown`. The wave-2 nginx delta turned out to be already applied.
- Next: decide the retention numbers (the code ships disabled); price the image/stt/tts seeds and the Anthropic catalog rows, cache rates included.

## 2026-07-26 · Real DeepSeek prices off the vendor page, cache rates editable
- What: `cache_read_price` / `cache_write_price` / `character_price` reachable through `PATCH` and the model card (they were columns from wave 2 that only SQL could set); real DeepSeek rates entered on prod from https://api-docs.deepseek.com/quick_start/pricing with `page` provenance — v4-pro 0.435/0.87 and cache read 0.003625 per 1M (was 0.27/1.10, copied from deepseek-chat), v4-flash 0.14/0.28/0.0028 (was unpriced).
- Why: the console reported $6.24 of DeepSeek spend over 30 days computed from prices belonging to a different model, and no cache rate meant cached tokens were charged at the full prompt rate.
- Files: router_mcp/web/api.py, web/static/js/pages/models.js, tests/test_registry_patch.py; prod registry rows via PATCH
- Fixes-on-the-fly: the first PATCH run silently left the cache rate at zero because the commit had not been pushed and `deploy.sh` pulled nothing — the deploy script reports the revision it moved to, worth reading.
- Next: wave 3 — run registry with progress and cancellation, line-by-line CLI output, `running`/`interrupted` recovery, multi-model mode, retention.

## 2026-07-26 · Console wave 2: honest money, operations, acceptance in a browser
- What: accounting stopped calling a missing rate a zero — `unpriced`, per-character TTS, cache/reasoning tokens at their own rates with the sum returned by its terms, notional subscription money kept out of real totals, and OpenRouter's own charge captured beside the registry figure; `GET /usage` groups spend five ways and splits the totals by price source with `is_lower_bound`, plus CSV export and the «Расход» tab; `GET /health/summary` and `POST /providers/{id}/probe` behind the gate with «Обзор» rebuilt on them; `GET /mcp/summary` with tool schemas and per-tool/per-client statistics from the log, and the MCP tab; «Модели» gained facet counts returned with the rows, mass deprecation with a listed confirmation and a working undo.
- Why: Wave 2 of `docs/UI_CONCEPT_v2.md`. §7 says the three accounting defects have to be fixed before the spend screen is drawn, or it shows confidently wrong numbers.
- Files: accounting/cost.py, registry/models.py, adapters/{base,openrouter,deepseek,claude_api,elevenlabs,claude_cli}.py, storage/database.py, config.py, bootstrap.py, web/{api,health,mcp_summary,views}.py, web/templates/*, web/static/js/pages/{overview,models,connections,logs,spend}.js, tests/{test_accounting,test_spend,test_health_mcp,test_acceptance}.py, tests/js/*, pyproject.toml
- Fixes-on-the-fly: the browser tests found the «Прогон» form showing no parameters at all when no provider is configured (the matrix was filtered to configured providers with no fallback); the node harness found a duplicate declaration and two helpers lost in a scripted refactor of the models page.
- Next: wave 3 — run registry with progress and cancellation, line-by-line CLI output, `running`/`interrupted` recovery, multi-model mode, retention.

## 2026-07-26 · Console wave 1: capabilities, dry run, five screens
- What: `/api/v1/capabilities` derives the parameter matrix from adapters' new `SUPPORTED_PARAMS` (ADR-0001 addendum) and serves the glossary from `web/labels.py` plus the server-fixed settings by env-var name; `POST /api/v1/plan` explains the routing without touching the network and answers even when nothing can run, with a verdict per rejected candidate; `GET /registry/tree` builds the picker cascade server-side; `PATCH /registry/models/{pair}` edits named columns only, guarded by a revision counter, with price protection re-keyed from row origin to price origin; five-item navigation with state in the address; «Прогон» generated from capabilities with two selection modes, fallback as one select and the estimate on the button; JSON viewer, and one inspector with a two-level timeline serving both «Прогон» and «Журнал».
- Why: Wave 1 of `docs/UI_CONCEPT_v2.md` — the console could show a result but not the path to it, and the form described fields no adapter read.
- Files: router_mcp/web/{capabilities,labels,api,views,pages}.py, web/templates/{base,run,models,logs,overview,connections}.html, web/static/{app.css,js/components/*,js/pages/*,js/core/format.js}, routing/router.py, registry/{service,models}.py, storage/database.py, adapters/*.py, domain/errors.py, docs/adr/{0001,0005}.md, tests/{test_capabilities,test_plan,test_registry_patch,test_pages_js,test_web}.py, tests/js/*
- Fixes-on-the-fly: the optimistic lock used `updated_at`, and two edits inside one second slipped through it — replaced by a `revision` column; sync's price guard was keyed on `source`, so a price typed into a catalog row was wiped by the next sync.
- Next: wave 2 — accounting (cache/reasoning tokens, `unpriced`, `provider_notional`), «Модели» with facets, «Обзор» health summary, the MCP tab, «Расход», Playwright.

## 2026-07-26 · Console wave 0: contracts under the UI
- What: `/api/v1` (bare `/api` kept for in-flight pages); one `Run` envelope built two ways in `web/views.py` with a key-parity test; typed error hierarchy (code + HTTP status + hint + `log_id` attached by the router) behind one handler, MCP tools get the same facts in the message; `request_logs` migration for channel/tool/client, HTTP attempts, provider status and request id, cache/reasoning tokens, `finished_at`; log list projected to table columns with cursor paging and filters, plus `GET /logs/{id}`; `params` reach `/api/tts` and `/api/cli`; blobs answer with a MIME whitelist, nosniff, immutable cache and byte ranges; `/health` trimmed to status; static skeleton (tokens.css, `core/*.js`, page ES modules, `?v=`), `app.js` and inline template scripts gone; `SUPPORTED_PARAMS` per adapter feeds both the payload and `ignored_params`.
- Why: The concept's wave 0 — without these the first UI wave ships on a shape that has to be rewritten by the third screen, and the console keeps hiding the path behind a result (latency, retries, error text and the failing log id all existed and never reached the eye).
- Files: router_mcp/domain/{errors,messages,__init__}.py, adapters/{base,openrouter,deepseek,claude_api,deepgram,elevenlabs,codex_image,codex_cli,claude_cli}.py, routing/router.py, registry/service.py, storage/database.py, mcp_server/tools.py, web/{api,views,pages}.py, web/templates/*, web/static/{app.css,css/tokens.css,js/**}, app.py, tests/{conftest,test_web_views,test_api_filters,test_blobs,test_escaping,test_web,test_modalities}.py, deploy/nginx-model-router.conf, AGENTS/SPEC.md, docs/UI_CONCEPT_v2.md
- Fixes-on-the-fly: the retry loop now records each try, so a 429 with the wait the provider asked for is data instead of a mystery in the latency; a read timeout logs `cost_source='cost_unknown'` rather than a confident zero; one app per test session (FastMCP's session manager runs once per process).
- Next: wave 1 — capabilities from `SUPPORTED_PARAMS`, `POST /plan`, the five-item navigation, the inspector with the two-level timeline.

## 2026-07-26 · Console UI concept v2 plus two P1 fixes it surfaced
- What: `docs/UI_CONCEPT.md` (v1, superseded) plus three reviews in `docs/reviews/` merged into `docs/UI_CONCEPT_v2.md`; fixed the two defects the reviews found in existing code - stored XSS in the console tables (`el()`/`row()` helpers, no `innerHTML` with data, regression test) and the missing nginx read timeout that answered 504 on long CLI runs.
- Why: The console showed the result and hid the path (plan, retries, raw JSON, latency, error text all exist in the data and never reached the screen); the two fixes are prerequisites for any UI work.
- Files: docs/UI_CONCEPT.md, docs/UI_CONCEPT_v2.md, docs/reviews/*, router_mcp/web/static/app.js, router_mcp/web/templates/{logs,registry,test}.html, tests/test_escaping.py, deploy/{nginx-model-router.conf,DEPLOY.md}, AGENTS/STATE.md
- Next: copy the nginx config to prod and reload; decide whether wave 0 of the concept starts now.

## 2026-07-25 · Registry freshness: sync, price provenance, fallback
- What: `ResponseTruncated` + logged `finish_reason`; per-provider `list_catalog()` with TTL/background/manual sync that deprecates (never deletes) retired models and stops seeds resurrecting them; price provenance fields with `cost_source='estimated'` for unconfirmed prices; per-request fallback policy (same/cheaper/pricier) with the substitution reported in the response and the log.
- Why: User feedback after the DeepSeek v4-pro switch: the registry served retired ids, a max_tokens cutoff read as "empty response", and the v4-pro price was copied from deepseek-chat.
- Files: adapters/{base,deepseek,claude_api,openrouter}.py, registry/{models,service}.py, routing/router.py, storage/database.py, accounting/cost.py, bootstrap.py, app.py, config.py, web/{api.py,templates/*}, mcp_server/*, tests/{test_fallback,test_registry_sync,test_web,test_smoke,test_adapters_parse}.py, AGENTS/SPEC.md, .env.example
- Fixes-on-the-fly: models from priceless catalogs stored zeros and looked cheapest — `price_is_unknown` now ranks them last and keeps them off the fallback ladder; `tests/test_web.py` cleared only the OpenRouter key, so the sync was calling the live DeepSeek API during tests.
- Next: deploy, refresh catalogs in prod, fill real DeepSeek prices in /registry.

## 2026-07-14 · Purge dead-family auth.json leftovers
- What: Deleted /opt/model-router-mcp/auth.json (+.bak) and repo-root auth.json — dead Jun 16 token family; nothing references them since the CODEX_AUTH_PATH repoint. Service healthy after removal.
- Why: User confirmed; dead OAuth credentials on disk are pure risk (ADR-0002 reuse-revocation).
- Files: host cleanup only; AGENTS/STATE.md
- Next: Phase 5 cont. — subscription/amortization UI; tune seed prices.

## 2026-07-14 · codex-cli live; codex-oauth shares the CLI grant
- What: `codex login --device-auth` done under modelrouter (verified via /api/cli); CODEX_AUTH_PATH repointed to that same auth.json (dev: keeper's ~/.codex); the image adapter now re-reads the file before refreshing so parallel writers stay on one rotation chain; stale "dedicated copy" docstring advice replaced.
- Why: One OAuth grant per client (openai-auth-sync ADR-0002); the /opt file held a dead Jun 16 token family.
- Files: router_mcp/adapters/codex_image.py, .env.example, AGENTS/{STATE,ENV,HISTORY}.md
- Next: delete dead auth.json leftovers (/opt auth.json + .bak, repo auth.json) after user confirms.

## 2026-07-14 · codex-cli infra + live `configured` flag
- What: codex 0.144.1 (vendored musl binary) installed into the service HOME and verified end-to-end via /api/cli; live `configured` field added to /api/registry/providers + «Доступен» column in the console; bootstrap comment fixed. Temporary auth.json copy removed — per openai-auth-sync ADR-0002 shared token families get revoked, each client logs in itself.
- Why: User asked to bring codex-cli up the same way and fix the misleading stale enabled flag.
- Files: router_mcp/web/api.py, router_mcp/web/templates/registry.html, router_mcp/bootstrap.py, tests/test_web.py, AGENTS/{SPEC,STATE,ENV}.md
- Next: user runs `codex login --device-auth` under modelrouter; re-auth the codex_image /opt token (dead family from Jun 16).

## 2026-07-14 · Prod claude-cli live (login + deploy + verify)
- What: Deployed 295fb28 (CLI_DEFAULT_CWD wiring); user completed the one-time subscription login and folder trust under modelrouter; verified /api/cli end-to-end (pwd → $HOME/workspace, usage, session_id, provider-reported cost).
- Why: Finish the prod claude-cli fix started the same day.
- Files: AGENTS/STATE.md (no code)
- Next: same install recipe for codex-cli; Phase 5 cont. — subscription/amortization UI.

## 2026-07-14 · Prod claude-cli: dedicated HOME + workspace cwd
- What: systemd drop-in (deploy/claude-cli.conf) gives the service HOME=/var/lib/model-router/home (+ReadWritePaths); isolated native claude 2.1.187 install inside it; new CLI_DEFAULT_CWD setting wired into both CLI adapters; prod runs in $HOME/workspace (also the cwd whitelist root).
- Why: ProtectHome=true masked /home — claude-cli was enabled in DB but undispatchable; runs must not execute in /opt (repo CLAUDE.md pickup, read-only fs, secrets nearby).
- Files: router_mcp/config.py, router_mcp/bootstrap.py, .env.example, deploy/claude-cli.conf, AGENTS/ENV.md, AGENTS/SPEC.md, AGENTS/STATE.md
- Next: one-time subscription login under modelrouter; live verify via /api/cli; same install recipe for codex-cli.

## 2026-07-14 · Mandate humanizer-ru skill for Russian prose
- What: Vendored https://github.com/smixs/humanizer-ru (SKILL.md + LICENSE) into .claude/skills/humanizer-ru/, un-ignored .claude/skills/ in .gitignore, added a mandatory Language Rule to AGENTS.md.
- Why: User request — every agent must run its Russian output through the humanizer-ru patterns.
- Files: .claude/skills/humanizer-ru/*, .gitignore, AGENTS.md, AGENTS/STATE.md
- Next: Phase 5 cont.; expose claude/codex binaries + auth to the prod service user (claude-cli currently unusable in prod despite enabled flag).

## 2026-06-02 · Fix — startup crash on masked service-user home
- What: resolve_executable now swallows OSError when probing ~/.nvm / candidate paths (PermissionError under systemd ProtectHome=true was crashing startup once /home/modelrouter/.nvm appeared). Added a regression test.
- Why: Prod deploy failed — service exited 3 with PermissionError on /home/modelrouter/.nvm/versions/node.
- Files: router_mcp/adapters/_subprocess.py, tests/test_cli.py
- Next: decide how to actually expose codex/claude to the prod service (PATH/ReadWritePaths vs ProtectHome).

## 2026-06-02 · Web UX — model picker + readable prices
- What: Test console gained a cascading model picker (provider→vendor→model→version, client-side from model_id) and now sends the provider hint; registry price table shows USD/1M tokens (uniform decimals, no exponents) with labelled Промпт/Ответ; manual-add form takes $/1M.
- Why: User: service provider wasn't selectable, OpenRouter list too long, prices shown in exponent form with no unit/label.
- Files: web/templates/test.html, web/templates/registry.html, web/static/app.js, web/static/app.css
- Next: Phase 5 cont. — subscription/amortization UI; tune seed prices.

## 2026-05-31 · Phase 4 — CLI engines (codex, claude)
- What: Added codex/claude CLI adapters (one-shot subprocess + JSON parsing), shared _subprocess helper with cwd whitelist, run_cli MCP tool + /api/cli, cli modality in the test console. Claude CLI total_cost_usd used as cost override.
- Why: Phase 4 — invoke local CLI agents alongside HTTP providers.
- Files: router_mcp/adapters/{_subprocess,codex_cli,claude_cli}.py, bootstrap.py, mcp_server/tools.py, web/{api.py,templates/test.html}, tests/test_cli.py
- Next: Phase 5 — registry admin polish, subscription/amortization UI.

## 2026-05-31 · Phase 3 — direct DeepSeek + Claude API adapters
- What: Added DeepSeek (OpenAI-compatible chat) and Claude (Anthropic Messages, raw httpx) adapters, seeded chat models with approximate prices; verified DeepSeek live end-to-end.
- Why: Phase 3 — direct provider connections beyond OpenRouter.
- Files: router_mcp/adapters/{deepseek,claude_api}.py, bootstrap.py, tests/test_adapters_parse.py
- Next: Phase 4 — CLI engines (codex via CodexRunner, claude).

## 2026-05-31 · Phase 2 — image / STT / TTS modalities
- What: Added Codex-image (OAuth), Deepgram (STT), ElevenLabs (TTS) adapters, seeded into the registry; MCP tools generate_image/transcribe/synthesize_speech; web API /api/image,/api/transcribe,/api/tts; test console modality UI; binary outputs via blob store.
- Why: Phase 2 — broaden modalities beyond chat.
- Files: router_mcp/adapters/{codex_image,deepgram,elevenlabs}.py, bootstrap.py, mcp_server/{tools,serialize}.py, web/{api.py,templates/test.html}, tests/test_modalities.py, tests/test_web.py
- Next: Phase 3 — direct DeepSeek + Claude API adapters.

## 2026-05-31 · Deploy wrapper — systemd + nginx/TLS + deploy.sh
- What: Added `/health`, optional `/mcp` Bearer auth (pure-ASGI, SSE-safe), and deploy artifacts (systemd unit, install.sh, deploy.sh, nginx conf, DEPLOY.md).
- Why: Run model-router-mcp as a managed, auto-restarting, HTTPS-exposed service on this host.
- Files: router_mcp/app.py, router_mcp/config.py, .env.example, deploy/*, docs/adr/0004-deployment-systemd-nginx.md, tests/test_auth.py, tests/test_web.py
- Next: Execute the install on the host; then Phase 2 (image/STT/TTS adapters).

## 2026-05-31 · Phase 0+1 — skeleton & OpenRouter chat slice
- What: Bootstrapped the project and shipped an end-to-end chat slice (OpenRouter → registry → router → cost → request_logs → MCP tools + web UI).
- Why: First iteration of the model-router MCP server per the approved plan.
- Files: router_mcp/* (config, domain, adapters, registry, routing, accounting, storage, blobs, mcp_server, web, app, main, bootstrap), tests/*, pyproject.toml, docs/adr/000{1,2,3}-*.md
- Next: Phase 2 — image (Codex), STT (Deepgram), TTS (ElevenLabs) adapters + tools.
