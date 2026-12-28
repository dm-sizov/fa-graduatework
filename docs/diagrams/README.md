# Схемы и диаграммы проекта

В каталоге собраны иллюстрации архитектуры, процессов и модели данных, а в подкаталоге `drawio/` лежат их исходники для редактирования в draw.io (diagrams.net).

## Основные схемы

| Схема | Назначение | Изображение | Исходник |
| --- | --- | --- | --- |
| IDEF0 A-0 | Контекст процесса амбулаторного сопровождения | [01_idef0_a0_context.png](01_idef0_a0_context.png) | [01_idef0_a0_context.drawio](drawio/01_idef0_a0_context.drawio) |
| IDEF0 A0 (декомпозиция) | Декомпозиция основных подпроцессов сопровождения (A1–A4) | [02_idef0_a1_decomp.png](02_idef0_a1_decomp.png) | [02_idef0_a1_decomp.drawio](drawio/02_idef0_a1_decomp.drawio) |
| UML Use Case | Варианты использования для пациента, врача и администратора | [03_uml_usecase.png](03_uml_usecase.png) | [03_uml_usecase.drawio](drawio/03_uml_usecase.drawio) |
| DFD уровня 1 | Потоки данных между ботом, кабинетом врача и БД | [04_dfd_level1.png](04_dfd_level1.png) | [04_dfd_level1.drawio](drawio/04_dfd_level1.drawio) |
| UML компонентов | Слои серверной части (`domain`, `application`, `infrastructure`) и входные модули | [05_uml_component_layers.png](05_uml_component_layers.png) | [05_uml_component_layers.drawio](drawio/05_uml_component_layers.drawio) |
| ER-модель | Логическая модель основных сущностей сопровождения | [06_er_core_logical.png](06_er_core_logical.png) | [06_er_core_logical.drawio](drawio/06_er_core_logical.drawio) |
| ГОСТ: триаж | Алгоритм детерминированной оценки состояния | [07_gost_triage_algorithm.png](07_gost_triage_algorithm.png) | [07_gost_triage_algorithm.drawio](drawio/07_gost_triage_algorithm.drawio) |
| ГОСТ: свободный текст | Маршрутизация текстовых сообщений пациента | [08_gost_free_text_pipeline.png](08_gost_free_text_pipeline.png) | [08_gost_free_text_pipeline.drawio](drawio/08_gost_free_text_pipeline.drawio) |
| BPMN | Сквозной процесс взаимодействия пациента, системы и врача | [09_bpmn_patient_doctor.png](09_bpmn_patient_doctor.png) | [09_bpmn_patient_doctor.drawio](drawio/09_bpmn_patient_doctor.drawio) |
| C4 Context | Системный контекст и внешние интеграции | [10_c4_context.png](10_c4_context.png) | [10_c4_context.drawio](drawio/10_c4_context.drawio) |
| C4 Containers | Контейнеры, базы данных и транспорт очередей | [11_c4_containers.png](11_c4_containers.png) | [11_c4_containers.drawio](drawio/11_c4_containers.drawio) |
| UML State Machine | Жизненные циклы напоминания и асинхронной консультации | [12_uml_state_lifecycle.png](12_uml_state_lifecycle.png) | [12_uml_state_lifecycle.drawio](drawio/12_uml_state_lifecycle.drawio) |
| UML Sequence | Сценарий опроса самочувствия, триажа и эскалации | [13_uml_sequence_triage.png](13_uml_sequence_triage.png) | [13_uml_sequence_triage.drawio](drawio/13_uml_sequence_triage.drawio) |
| Обработка ИИ | Шлюз деидентификации, обращение к LLM и проверка ответа | [14_deid_llm_pipeline.png](14_deid_llm_pipeline.png) | [14_deid_llm_pipeline.drawio](drawio/14_deid_llm_pipeline.drawio) |
| Развёртывание | Топология Docker Compose и обратного прокси NGINX | [15_deploy_docker_nginx.png](15_deploy_docker_nginx.png) | [15_deploy_docker_nginx.drawio](drawio/15_deploy_docker_nginx.drawio) |
| IDEF3 | Сценарий контроля приверженности и закрытия окна приёма | [16_idef3_adherence_process.png](16_idef3_adherence_process.png) | [16_idef3_adherence_process.drawio](drawio/16_idef3_adherence_process.drawio) |
| Макеты интерфейса | Экранные формы веб-кабинета врача | [17_wireframes_ui.png](17_wireframes_ui.png) | [17_wireframes_ui.drawio](drawio/17_wireframes_ui.drawio) |
| ArchiMate | Слоистая структура прототипа от интерфейса до инфраструктуры | [18_archimate_layered.png](18_archimate_layered.png) | [18_archimate_layered.drawio](drawio/18_archimate_layered.drawio) |
| Очереди и восстановление | Taskiq, транзакционный outbox и минутный контроль зависших задач | [19_taskiq_outbox_recovery.png](19_taskiq_outbox_recovery.png) | [19_taskiq_outbox_recovery.drawio](drawio/19_taskiq_outbox_recovery.drawio) |

## Обзорные приложения

| Приложение | Назначение | Изображение | Исходник |
| --- | --- | --- | --- |
| Общая архитектура | Сводная схема компонентов и связей прототипа | [app1_full_architecture.png](app1_full_architecture.png) | [app1_full_architecture.drawio](drawio/app1_full_architecture.drawio) |
| Полная ER-диаграмма | Все таблицы PostgreSQL и связи между ними | [app2_full_er_27_tables.png](app2_full_er_27_tables.png) | [app2_full_er_27_tables.drawio](drawio/app2_full_er_27_tables.drawio) |
| Диалоги бота | Дерево диалоговых сценариев (2-шаговое удаление ПДн) и порядок 10 маршрутизаторов `ROUTER_ORDER` | [app3_dialog_flows_routing.png](app3_dialog_flows_routing.png) | [app3_dialog_flows_routing.drawio](drawio/app3_dialog_flows_routing.drawio) |
