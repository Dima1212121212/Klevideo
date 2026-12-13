# Локальный CLI — прямой ComfyUI и Mago

## Веб-студия

В маршруте ComfyUI планирование, локальная проверка кадров и правка дикторского текста используют нативный узел `SimpleQwenVLggufV2`. Он читает уже скачанные веса GGUF и проектор с диска 4090. Сервис Ollama для этого маршрута не требуется.

Открой `production/local_video/start_web.cmd` двойным щелчком. Студия откроется на `http://127.0.0.1:8765`. В браузере можно запустить ролик через ComfyUI, проверить ход работы, возобновить остановленный прогон и скачать готовый MP4. История читается из `production/projects/local_video_runs`, журналы веб-запусков сохраняются в `.web_jobs` внутри этой папки. Закрытие вкладки не останавливает генерацию.

В разделе **Аватар MiniMax H3** можно выбрать портрет и до восьми дополнительных
изображений, размер кадра, четыре или восемь шагов, детализацию референсов и сид.
Для одного плана можно загрузить готовую озвучку. Подраздел **Аватарный ролик
из нескольких сцен** принимает до двенадцати описаний с отдельными репликами,
длительностью и темпом речи. Воркер ставит реплики Drama 3 с голосом
`klenov_4.ogg` в очередь, отправляет сцены MiniMax по мере готовности звука
и собирает `final.mp4`. Состояние, графы и ID задач остаются в папке прогона.
Чтобы возобновить остановленный аватарный прогон, выполни из корня репозитория
`& .\production\local_video\.venv\Scripts\python.exe .\production\local_video\avatar_batch.py .\production\projects\local_video_runs\<ID>`.

## Shorts Studio

Отдельная вкладка для ручных сцен MiniMax, Drama 3, ACE-Step, звуковых эффектов и монтажа 9:16. [Как пользоваться Shorts Studio](SHORTS_STUDIO.md).

## Запуск нового ролика

Для собственного голоса положи референс на 4090 в `ComfyUI/input`.
В консоли введи имя файла, например `Voice.wav`, в поле референса Drama 3.
Этот файл имеет приоритет над пресетом. Пустое поле оставляет голос пресета,
например `klenov`. Для запуска с флагами есть `--voice-reference Voice.wav`.
Для воспроизведения прогона сохрани исходный аудиофайл под тем же именем.

### Контрольные точки производства

1. **Бриф и сценарий.** Зафиксировать параметры, исходные факты, оценки трёх
   завязок, выбор судьи и план с длительностями. Mago должен подтвердить,
   что его сцены привязаны к этому плану.
2. **Изображение и движение.** Сохранить оценки ассетов и ключевых кадров,
   конкретные причины повторов и квитанции. Второй дубль сцены последний.
3. **Дикторский текст.** Qwen читает все реплики подряд, сверяет черновик
   Mago с планом и фактами и при необходимости переписывает его. Текст должен
   звучать как один рассказ от вопроса до ответа. Сравнения требуют
   конкретного проверяемого ориентира, а терминам нужно объяснение.
4. **Звук и экспорт.** Озвучить итоговые реплики в Drama 3, уложить их
   в монтаж без обрезки и ускорения свыше ×1,5 в новых прогонах, приглушить музыку под
   речь. Проверить длительность, кадры, непрерывность и декодирование
   дорожек. Статус визуальной проверки и ASR смотри в `result.json`.
5. **Возобновление.** С тем же ID использовать сохранённые результаты
   и сверять квитанции. После успешного экспорта `resume` проверяет хеш
   готового MP4. Для нового брифа нужен новый ID.

Для обоих маршрутов на 4090 нужны работающие Ollama и ComfyUI. Маршруту Mago нужна также открытая интерактивная сессия Mago. На ноутбуке открой PowerShell в корне `SL_VideoTech`:

```powershell
$py = '.\production\local_video\.venv\Scripts\python.exe'
$project = '.\production\projects\local_video_runs'
$runId = 'video_' + (Get-Date -Format 'yyyyMMdd_HHmmss')
& $py .\production\local_video\cli.py doctor --project $project
if ($LASTEXITCODE -eq 0) {
    & $py .\production\local_video\cli.py run --project $project --run-id $runId
}
```

Для прямого маршрута положи составной PNG/JPEG в свою папку проекта и введи его путь в диалоге. Маршрут можно также выбрать заранее флагом `--route`. Команды с брифом и творческими параметрами для запуска без диалога:

```powershell
& $py .\production\local_video\cli.py doctor --project $project --route comfy
& $py .\production\local_video\cli.py run --project $project --run-id direct_01 --route comfy --non-interactive --brief-file "$project\brief.md" --reference "$project\reference.png" --duration 12s --style 'стабильная макросъёмка' --voice klenov --audience 'широкая аудитория' --language ru --aspect 16:9 --purpose 'научпоп' --qa-backend codex --imagegen-limit 0
& $py .\production\local_video\cli.py doctor --project $project --route mago
& $py .\production\local_video\cli.py run --project $project --run-id mago_01 --route mago --non-interactive --brief-file "$project\brief.md" --duration 12s --style 'стабильная макросъёмка' --voice klenov --audience 'широкая аудитория' --language ru --aspect 16:9 --purpose 'научпоп' --qa-backend qwen --imagegen-limit 1
```

Маршрут и генератор референсов фиксируются в `resolved_settings.json`. Если
свой PNG/JPEG не указан, `--reference-backend codex` запускает один сеанс
Codex, в котором он изучает сценарий, выбирает нужные изображения и создаёт
их. `--imagegen-limit` задаёт потолок до 25 изображений. Codex может
закончить раньше. Принятые PNG и журнал хранятся в
`imagegen/direct_reference_batch/`. После завершения сеанса H3 запускается
через ComfyUI. При оценке референса 7/10 или ниже возможен отдельный вызов
ImageGen для исправления, если в бюджете осталось место.

`--reference-backend qwen` использует один общий референс от локального
Qwen Image 2512. Этот режим требует установленных весов 2512. Бюджет
ImageGen в нём ограничен восемью и используется для облачных исправлений.
При бюджете 0 локальная генерация продолжает работать.

### Контракт H3 на 4090

- ComfyUI 0.45.0, производственный шаблон `schemas/h3_fast4_v1.json`. Сэмплирование Euler, четыре шага, checkpoint `minimax_h3_ref2va_pruned_int8_convrot.safetensors`, LoRA `minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors`. `MiniMaxH3ReferenceToVideo` принимает `clip`, `prompt`, `width`, `height`, `length`, `ref_image_size` (`match` или `max`) и до девяти входов `ref_images.ref_image_N` от `LoadImage`. Конвейер использует `match`, 24 кадра/с и размер, кратный 32. H3 округляет число кадров по сетке `17k+5`; сборка FFmpeg подрезает до запланированной границы плана. В истории `SaveVideo` выдаёт один MP4 в `outputs["17"]["images"]`.
- Отдельный граф `MiniMaxH3ImageToVideo` с `minimax_h3_fl2va_pruned_int8_convrot.safetensors` успешно отрендерил на 4090 вариант `first_frame` и вариант `first_frame` + `last_frame` при 448×256 и 124 кадрах. Последний кадр варианта с двумя изображениями оказался ближе к заданному конечному изображению. Схемы, точные графы, квитанции и сравнение в `production/projects/ice_comfy_live/h3_contract_01`. Этот контрольный граф пока не включён в варианты производственного планировщика.
- Прямой прогон `ice_comfy_01` сохраняет план и референсы в `direct_plan.json`, точные графы, ID и хеши в `h3/`. При возобновлении используются прежние ID задач. Если задача не подтверждается ни очередью, ни историей, процесс останавливается с причиной.

Контрольный `ice_comfy_01` получил 12 с и 288 кадров, два отдельных плана по 6 с. У второго плана осталась фактическая ошибка в начале, поэтому он отмечен `needs_review`. Сравнительные кадры лежат в `production/projects/ice_comfy_live/visual_comparison`, повторный `resume` и проверка декодирования — в `ice_comfy_01_comparison/comparison.json`. В `speech/attempt_1/request.json` лежит точный граф Drama 3, рядом с папкой `speech` — сырые `voice_*.flac` и результаты проверки ключевой фразы. Эксперимент с форматами plain, speaker и speaker + pause хранится отдельно в `drama_contract_01`.

Контрольная версия с исправленной подложкой лежит в `production/projects/ice_comfy_live/audio_balance_01`. FFmpeg повторил звучащий отрезок ACE-Step с кроссфейдом 0,4 с. После приглушения музыка на участках речи оказалась тише голоса на 20,93 и 15,63 дБ. Декодированные видеокадры совпали с `ice_comfy_01`. Точные графы H3 и история генерации хранятся в исходном прямом прогоне.

Введи бриф, закончи отдельной строкой `/end`. Задай длительность, стиль, голос, аудиторию, язык, формат и цель. Можно выбрать `auto`. Для голоса Klenov введи `klenov`. После выбора режима проверки и лимита ImageGen нажми Enter на итоговом экране, чтобы запустить производство. CLI покажет текущий этап и число готовых сцен. Готовый файл появится в `$project\$runId\video.mp4`, рядом будут сценарий, дикторский текст и отчёт `result.json`.

- **qwen** проверяет картинки и кадры локально. **codex** отправляет превью и короткие описания в подписочный Codex (`gpt-6.2-sol`, `low` по умолчанию). Проверь вход через ChatGPT командой `codex.cmd login status`. Один запрос проверяет первые ассеты, при необходимости второй проверяет исправленные, отдельный запрос проверяет ключевые кадры всех первых видеодублей. Подтверждённый существенный дефект даёт один повтор сцены. Число вызовов и usage сохраняются в `result.json`.
- **ImageGen** вызывается независимо от режима проверки для точной надписи или после двух слабых локальных генераций ассета. Лимит от 0 до 8 на ролик. Если необходимый референс не помещается в бюджет, прогон ставится на паузу с причиной.
- Для научпопа положи короткий `facts.md` с проверенными фактами и источниками в папку проекта. Qwen использует его при составлении сценария и при редактуре дикторского текста по черновику Mago. Drama 3 озвучивает итоговые реплики. FFmpeg подгоняет речь до ×1,25, а для более длинных реплик предусмотрено одно сокращение текста и повторная озвучка.

Если прогон прервался, возобнови его с тем же ID. Для другого ролика задай новый ID.

```powershell
& $py .\production\local_video\cli.py resume --project $project --run-id $runId
```

Живой тест на 4090 в режиме `codex` сохранён в `production/projects/ice_density_live/ice_density_codex_01`. Ролик длится 13 с, результат и показатели usage находятся в `result.json`, проверка звука, ID задач ComfyUI и хеши до и после `resume` — в `verification.json`. Для этого теста потребовалось согласовать сценарий с объединённой сценой Cast и возобновить прогон по квитанциям после исправлений.

## Минутный «Олимп» и его рабочая папка

В обычном PowerShell на ноутбуке, из корня проекта:

```powershell
$python = 'production/local_video/.venv/Scripts/python.exe'
$project = 'production/projects/olympus_autonomous_60s'
& $python production/local_video/cli.py doctor --project $project
& $python production/local_video/cli.py run --project $project --brief-file "$project/idea.txt" --non-interactive --run-id olympus_60s_01
```

Запускай `run` после успешного `doctor`. Команда открывает SSH-туннель при
необходимости. На 4090 потребуется уже открытая интерактивная сессия с Mago
0.20.2 и установленные компоненты прошлого пилота. Worker использует
отдельную папку `SLVideoWorker` с проверяемым ACL и задания Task Scheduler от
имени подключённой учётной записи, с ограниченным RunLevel. Изоляция защищает
файлы запросов от других обычных пользователей. Рабочий стол и зависимости
Mago остаются в текущей учётной записи.

```powershell
& $python production/local_video/cli.py status --project $project --run-id olympus_60s_01
& $python production/local_video/cli.py resume --project $project --run-id olympus_60s_01
```

Контроллер показывает этапы и число готовых сцен. Он ждёт Mago, но может
сообщить о занятой видеокарте, неожиданном интерфейсе или незавершённой
квитанции. `resume` проверяет ту же заявку и файлы, результат которой
неизвестен. Полный процесс создаёт `video.mp4`, `result.json`,
`shot_reviews.json` и технический журнал прогона.

Если запуск остановился на отсутствии `Create project`, продолжи через
`resume` с тем же run ID. Воркер сам открывает **Mago Director** и ищет
локальный проект. Повтор навигации возможен, когда предыдущая квитанция
подтверждает отказ до отправки создания проекта.

Qwen работает локально. Низкая общая оценка, лёгкое изменение рельефа и
плановая склейка сами по себе не запускают повтор. Для повтора нужен
заметный дефект, подтверждённый повторным просмотром соседних кадров
одного плана. Максимум два дубля сцены.

Подписочный ImageGen вызывается при точной надписи или после двух
неудачных локальных попыток конкретного ассета. После двух неудач он
даёт референс для третьей локальной генерации. Сам Codex не ведёт прогон.
Для ImageGen используется `gpt-6.2-sol` с `low` или `medium`.
В текущем профиле лимит — восемь вызовов ImageGen. Данные об использовании из CLI
записываются при наличии без пересчёта в долю недельной нормы.

Минутный `olympus_60s_01` завершён на 4090 через обычный `resume`.
Квитанции, причины остановок и результаты проверок перечислены в
`production/projects/olympus_autonomous_60s/olympus_60s_01/DECISIONS.md`.
`run` требует новый run ID. Для уже начатого или завершённого прогона
используй его прежний run ID с `resume`.

## Историческая справка по 15-секундному пилоту

Рабочий проект: `production/projects/olympus_local_pilot`. Запускать из корня репозитория.
Python контроллера: `production/local_video/.venv/Scripts/python.exe`.
Зависимости закреплены в `requirements.lock.txt`; глобальные среды не изменялись.

```powershell
python -m venv production/local_video/.venv
production/local_video/.venv/Scripts/python.exe -m pip install -r production/local_video/requirements.lock.txt
production/local_video/.venv/Scripts/python.exe production/local_video/cli.py doctor
production/local_video/.venv/Scripts/python.exe production/local_video/cli.py plan --list-voices
production/local_video/.venv/Scripts/python.exe production/local_video/cli.py plan --brief-file production/projects/olympus_local_pilot/idea.txt --config production/projects/olympus_local_pilot/project.json --non-interactive
production/local_video/.venv/Scripts/python.exe production/local_video/cli.py status --run-id qwen_001
production/local_video/.venv/Scripts/python.exe production/local_video/cli.py resume --run-id qwen_001
```

На ноутбуке нужен настроенный SSH-туннель к Ollama `127.0.0.1:11435` и ComfyUI
`127.0.0.1:8189`. На 4090 сами сервисы доступны через loopback. Их существующий
общесистемный listen не изменялся; doctor зафиксировал внешние bind-адреса.
`production/workers/ssh4090.ps1` передаёт фиксированные скрипты по SSH, останавливает
весь блок при ошибке. Не заменять этот механизм произвольными командами из ответа LLM.

Приоритет параметров: флаги → config → project/profile → auto. В TTY идея заканчивается
строкой `/end`; для автоматизации нужны `--brief-file` или `--brief-stdin`.
`--all-auto`, `--voice-hint`, `--reference`, разрешение, FPS, seed и раздельные бюджеты
поддерживаются. Явный голос `klenov` не заменяется. `resume` использует сохранённые
настройки и кэш Qwen; новый вход требует нового run_id.

Контроллер использует настоящий StateGraph и SQLite checkpoints. Журнал адаптера Comfy
фиксирует intent до submit и prompt_id после него; неизвестный исход требует сверки
queue/history, не слепого повтора. ImageGenAdapter использует только подписочный
`codex exec` и проверенный файл конкретного запроса, сохраняет бюджет и блокирует
неизвестный исход. Облачный QA в пилоте выключен.

15-секундный пилот проведён ограниченными UIA-скриптами
`workers/ui4090.ps1` в интерактивной сессии 4090.
Каждое действие имеет request_id и readback. Мутации БД Mago напрямую не выполняются.
Ручной checkpoint остаётся, если нет проверенного UI-перехода/свежей квитанции.

Отчёт пилота фиксирует ручную последовательность и первоначальные оценки.
Отзыв пользователя о третьей сцене добавлен как калибровочный пример.

Проверки: `test_pipeline.py` (13 тестов), `test_cli.py` (реальный CMD/UTF-8 и ошибки
входов). Offline fixture — отдельный `offline_001`; он не считается GPU-прогоном.
Подробности реальных запусков, дефекты и оставшиеся шаги — в `projects/olympus_local_pilot/REPORT.md`.
