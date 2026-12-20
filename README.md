# ВышМаркет


## Что реализовано

На Python 3.13 и FastAPI реализованы счета, пополнение баланса и заказы с асинхронной оплатой. Зависимости устанавливаются через `uv`. Клиенты работают через API Gateway, который направляет запросы к нужному сервису и показывает общий Swagger UI.

| Компонент | За что отвечает |
| --- | --- |
| API Gateway | Направляет `/accounts` в Payments Service, а `/orders` в Orders Service. |
| Payments Service | Открывает счета, пополняет баланс и списывает деньги за заказы. |
| Orders Service | Создаёт заказы, хранит их статусы и возвращает заказы пользователя. |
| RabbitMQ | Передаёт запросы на оплату и её результаты между сервисами. |

У Orders и Payments отдельные базы SQLite. В Docker Compose базы и данные RabbitMQ лежат в именованных томах и сохраняются при пересоздании контейнеров.


## Как проходит оплата

1. Orders Service в одной транзакции сохраняет заказ со статусом `NEW` и запрос на оплату в Transactional Outbox. Клиент сразу получает заказ, а фоновая задача отправляет запрос в очередь `payment.requests`.
2. Payments Service сохраняет запрос в Transactional Inbox и подтверждает его RabbitMQ после коммита. Inbox использует `order_id` как первичный ключ, поэтому повторная доставка не создаёт вторую задачу на списание.
3. Payments Service одним коммитом списывает деньги при достаточном балансе, отмечает запрос обработанным и кладёт результат в свой Outbox. Пополнение и списание выполняются атомарными SQL-запросами, а SQLite сериализует запись. Если счёта нет или денег недостаточно, в Outbox записывается отказ.
4. Результат приходит в очередь `payment.results`. Orders Service переводит заказ из `NEW` в `FINISHED` или `CANCELLED`. Повтор результата оставляет итоговый статус прежним.

Очереди долговечны, а сообщения помечаются как персистентные. Сервис удаляет запись из Outbox после подтверждения публикации брокером. При сбое запись остаётся в базе и может быть опубликована повторно. RabbitMQ также повторно доставляет сообщения, которые потребитель не успел подтвердить. Это даёт доставку at-least-once, а проверка `order_id` защищает от повторного списания.


## Эндпоинты

Передавайте `X-User-Id` в каждом запросе. Суммы и баланс выражены в целых копейках. Сумма операции должна быть положительной, предел для суммы и баланса — 10¹⁵ копеек.

| Метод и путь | Что делает | Ответ |
| --- | --- | --- |
| `POST /accounts` | Открывает счёт для пользователя. Тело запроса не требуется. | `201` с нулевым балансом, `409` если счёт уже есть. |
| `POST /accounts/top-up` | Пополняет счёт. Тело содержит `amount`. | `200` с новым балансом, `404` если счёт отсутствует, `409` при превышении лимита баланса. |
| `GET /accounts/balance` | Показывает текущий баланс. | `200` с балансом, `404` если счёт отсутствует. |
| `POST /orders` | Создаёт заказ и регистрирует запрос на оплату. Тело содержит `amount` и `description`. | `201` с заказом, его `id` и статусом `NEW`. |
| `GET /orders` | Возвращает заказы пользователя, начиная с последних. | `200` со списком, в том числе пустым. |
| `GET /orders/{order_id}/status` | Показывает статус заказа по его UUID. | `200` с `id` и `status`, `404` если заказ отсутствует или принадлежит другому пользователю. |


## Запуск

Из корня проекта запустите Compose.

```bash
docker compose --project-directory . -f docker/docker-compose.yml up --build
```

API доступен на `http://localhost:8000`. Документация всех операций доступна в [Swagger UI](http://localhost:8000/docs).

Для запуска без Docker поднимите RabbitMQ на `127.0.0.1:5672` и выполните `uv sync --locked`. Запустите каждое приложение в отдельном терминале.

```bash
uv run --locked uvicorn src.payments:app --port 8001
uv run --locked uvicorn src.orders:app --port 8002
uv run --locked uvicorn src.gateway:app --port 8000
```

При другом адресе или учётных данных RabbitMQ задайте `AMQP_URL` для Orders и Payments. По умолчанию используется `amqp://guest:guest@127.0.0.1:5672/`.


## Проверка через curl

Сценарий открывает счёт, пополняет его на 1000 копеек и оплачивает заказ на 300. После оплаты на счёте остаётся 700 копеек. Следующий заказ на 701 копейку переходит в `CANCELLED`, баланс остаётся прежним.

```bash
api=http://localhost:8000
user_header="X-User-Id: curl-demo-$(python3 -c 'from uuid import uuid4; print(uuid4())')"

request() {
  curl -fsS -H "$user_header" "$@"
}

json_field() {
  python3 -c 'import json, sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"
}

wait_for_status() {
  local order_id=$1 expected=$2 attempt response status
  for ((attempt = 0; attempt < 30; attempt++)); do
    response=$(request "$api/orders/$order_id/status") || return 1
    status=$(printf '%s\n' "$response" | json_field status) || return 1
    if [[ $status != NEW ]]; then
      printf '%s\n' "$response"
      [[ $status == "$expected" ]]
      return
    fi
    sleep 1
  done
  printf 'Заказ %s остался в статусе NEW\n' "$order_id" >&2
  return 1
}

request -w '\n' -X POST "$api/accounts"
request -w '\n' -H 'Content-Type: application/json' \
  -d '{"amount":1000}' "$api/accounts/top-up"

paid_order=$(request -H 'Content-Type: application/json' \
  -d '{"amount":300,"description":"Покупка"}' "$api/orders" | json_field id)
wait_for_status "$paid_order" FINISHED

rejected_order=$(request -H 'Content-Type: application/json' \
  -d '{"amount":701,"description":"Покупка сверх баланса"}' "$api/orders" | json_field id)
wait_for_status "$rejected_order" CANCELLED

request -w '\n' "$api/orders"
request -w '\n' "$api/accounts/balance"
```


## Использование ИИ

В работе использовался генеративный ИИ (Google Search AI) для поиска необходимой документации, написания SQL запросов, тестирования в bash через curl, а также исправления возникших ошибок в Dockerfile и docker-compose. 
