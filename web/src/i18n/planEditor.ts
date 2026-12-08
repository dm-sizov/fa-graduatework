export const PLAN_EDITOR_RU = {
  referencedInRulesBadge: "Используется в правилах оценки",
  referencedMetricDeleteHint:
    "Нельзя удалить показатель, который используется в правилах оценки состояния.",
  template: {
    existingDescription:
      "Можно повторно загрузить иллюстративный шаблон протокола: текущие несохранённые изменения в редакторе будут заменены.",
    replaceButton: "Загрузить шаблон",
    confirmTitle: "Заменить текущий черновик шаблоном?",
    confirmDescription:
      "Все текущие пункты, опросы, показатели, памятки и правила в редакторе будут заменены данными выбранного шаблона. Сохранённые ранее версии плана останутся в истории.",
    confirmAction: "Заменить черновик",
  },
  items: {
    duplicateButton: "Дублировать",
    copySuffix: "(копия)",
    presetsLabel: "Готовые варианты расписания",
    presetMorning: "Утром (08:00)",
    presetMorningEvening: "Утро и вечер (08:00, 20:00)",
    presetThreeTimes: "3 раза в день",
    presetEvery12Hours: "Каждые 12 ч",
    advancedToggle: "Дополнительные настройки",
  },
  checkins: {
    title: "Опросы самочувствия",
    description:
      "Вопросы для пациента в боте. Отключённые опросы не попадут в новую версию плана.",
    manualRunHint:
      "Расписание отправки для опросов не используется: пациент запускает опрос в боте командой /checkin или кнопкой «Опрос».",
    addButton: "Добавить опрос",
    empty: "Опросы самочувствия не настроены.",
    surveyNumberPrefix: "Опрос",
    enabledLabel: "Опрос активен",
    disabledBadge: "Отключён",
    disabledNotice:
      "Этот опрос отключён и не войдёт в новую сохранённую версию плана.",
    deleteBlockedHint:
      "Опрос нельзя отключить или удалить, пока его вопросы используются в правилах оценки.",
    fieldTitle: "Название опроса",
    fieldTitlePlaceholder: "Например: Ежедневный опрос о самочувствии",
    questionsHeading: "Вопросы опроса",
    addQuestionButton: "Добавить вопрос",
    questionsEmpty: "Добавьте хотя бы один вопрос в активный опрос.",
    questionNumberPrefix: "Вопрос",
    questionDeleteBlockedHint:
      "Вопрос используется в правилах оценки: удаление и смена типа недоступны.",
    fieldQuestionText: "Текст вопроса",
    fieldQuestionType: "Тип ответа",
    fieldRequired: "Обязательный вопрос",
    fieldMin: "Минимум",
    fieldMax: "Максимум",
    optionsHeading: "Варианты ответа",
    addOptionButton: "Добавить вариант",
    optionLabelPlaceholder: "Текст варианта ответа",
    optionReferencedBadge: "Используется в правилах",
    optionDeleteBlockedHint:
      "Вариант используется в правилах оценки: текст можно менять, удаление заблокировано.",
    questionTypes: {
      bool: "Да / Нет",
      scale: "Шкала (целые числа)",
      choice: "Выбор варианта",
      number: "Число",
      text: "Свободный текст",
    },
  },
  safety: {
    redFlagsTitle: "Дополнительные тревожные симптомы",
    redFlagsDescription:
      "Ключевые слова и фразы в свободных сообщениях пациента, требующие срочной реакции.",
    redFlagsSystemNotice:
      "Базовый список тревожных симптомов работает всегда. Ниже можно добавить фразы для этого плана.",
    addRedFlagButton: "Добавить фразу",
    redFlagsEmpty: "Дополнительные тревожные фразы не добавлены.",
    redFlagPlaceholder: "Например: сильное головокружение при вставании",
    cardsTitle: "Обучающие карточки (памятки)",
    cardsDescription:
      "Краткие памятки для пациента, которые бот отправляет по теме или ключевым словам.",
    addCardButton: "Добавить карточку",
    cardsEmpty: "Обучающие карточки не добавлены.",
    cardNumberPrefix: "Карточка",
    fieldCardTitle: "Заголовок карточки",
    fieldCardKeywords: "Ключевые слова (через запятую)",
    fieldCardBody: "Текст памятки",
  },
  triageRules: {
    description:
      "Правила автоматической оценки состояния по ответам и показателям. Набор правил сохраняется из шаблона.",
    ruleSummaryFallback: "Условие оценки по плану",
    adherenceLabel: "Приверженность",
    missStreakLabel: "Пропусков подряд",
    flagLabel: "Отметка состояния",
    answerFallback: "Ответ",
    metricFallback: "Показатель",
    boolYes: "Да",
    boolNo: "Нет",
    opIn: "один из",
    andJoiner: " И ",
    orJoiner: " ИЛИ ",
    notPrefix: "Не выполняется: ",
  },
  validation: {
    keyAutoInvalid:
      "Не удалось сформировать корректный внутренний код. Проверьте название.",
    keyDuplicate: "Названия в этом разделе не должны давать одинаковый код.",
    checkinTitleRequired: "Укажите название опроса (1–160 символов).",
    checkinSlugDuplicate:
      "Названия активных опросов должны быть разными.",
    checkinQuestionsRequired:
      "Добавьте хотя бы один вопрос в каждый активный опрос.",
    questionTextRequired: "Укажите текст вопроса (1–500 символов).",
    questionIdDuplicate:
      "Коды вопросов должны быть уникальными во всех опросах плана.",
    questionScaleBounds:
      "Для шкалы укажите целые значения минимума и максимума (минимум строго меньше максимума).",
    questionNumberBounds:
      "Для числового вопроса укажите корректные минимум и максимум (минимум строго меньше максимума).",
    questionChoiceOptionsMin:
      "Для вопроса с выбором добавьте минимум 2 варианта ответа.",
    questionChoiceOptionLabel:
      "Укажите текст для каждого варианта ответа (1–160 символов).",
    questionChoiceOptionDuplicate:
      "Варианты ответа в вопросе должны быть уникальными.",
    questionTextNoBoundsOrOptions:
      "Текстовый вопрос не должен содержать числовых границ или вариантов ответа.",
    questionBoolNoBoundsOrOptions:
      "Вопрос «Да / Нет» не должен содержать числовых границ или вариантов ответа.",
    redFlagKeywordInvalid:
      "Тревожная фраза не может быть пустой и не должна превышать 160 символов.",
    cardTitleRequired: "Укажите заголовок карточки (1–160 символов).",
    cardBodyRequired:
      "Укажите текст памятки (1–3000 символов).",
    cardKeywordsInvalid:
      "Каждое ключевое слово карточки не должно превышать 120 символов.",
  },
  history: {
    formatIntervalSchedule(intervalHours: number, anchorTime: string): string {
      return intervalHours === 1
        ? `каждый час с ${anchorTime}`
        : `каждые ${intervalHours} ч с ${anchorTime}`;
    },
  },
} as const;
