"""ILIE hierarchical, multi-label, bilingual (English + Persian) content taxonomy and rule-based classifier.

Method (honest label: `rule_based_lexicon`): normalized unigrams/bigrams/trigrams are matched against a curated lexicon.
Sub-category terms weigh 2, category-level terms weigh 1. A category needs enough weighted evidence AND a margin over the
runner-up, otherwise the result is `Unknown` (never an arbitrary label). Output carries evidence strength and uncertainty.
Lexicon extensions promoted through the learning pipeline are merged at load time (see ilie_cx_learning)."""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict

from . import ilie_text as T

TAXONOMY_VERSION_BASE = "tax-1.0"


def _t(s: str) -> list[str]:
    return [T.normalize(x) for x in s.split(",") if x.strip()]


# primary -> {"_": generic terms, subcategory: terms}
TAXONOMY: dict[str, dict[str, list[str]]] = {
    "Artificial Intelligence": {
        "_": _t("ai, artificial intelligence, neural network, neural networks, model training, algorithm, هوش مصنوعی, شبکه عصبی, الگوریتم هوشمند"),
        "Large Language Models": _t("llm, llms, gpt, chatgpt, language model, language models, transformer, prompt, prompting, token, tokens, claude, gemini, llama, fine-tuning, fine tuning, context window, مدل زبانی, مدل های زبانی, چت جی پی تی, پرامپت"),
        "Generative AI": _t("generative ai, generative, diffusion, midjourney, stable diffusion, text to image, text to video, image generation, sora, هوش مصنوعی مولد, تولید تصویر"),
        "Computer Vision": _t("computer vision, object detection, image recognition, yolo, segmentation, opencv, face detection, بینایی ماشین, تشخیص تصویر, تشخیص شی"),
        "AI Agents": _t("calls tools, second agent, reviews the output, ai agent, ai agents, agent, agents, agentic, autonomous agent, tool use, function calling, mcp, multi agent, ایجنت, عامل هوشمند, عامل خودکار"),
        "Machine Learning": _t("machine learning, deep learning, training data, dataset, supervised, unsupervised, reinforcement learning, regression, classifier, gradient, overfitting, یادگیری ماشین, یادگیری عمیق, داده آموزشی, یادگیری تقویتی"),
        "AI Research": _t("ai research, benchmark, benchmarks, arxiv, paper, state of the art, sota, scaling laws, alignment, interpretability, پژوهش هوش مصنوعی"),
        "AI Applications": _t("ai tools, ai assistant, copilot, automation with ai, ai workflow, use ai, ai powered, ابزار هوش مصنوعی, دستیار هوشمند"),
        "Local AI": _t("local ai, local model, ollama, llama.cpp, on device, on-device, self hosted, self-hosted, run locally, quantization, gguf, هوش مصنوعی محلی, اجرای محلی"),
        "AI Hardware": _t("gpu, gpus, cuda, tpu, nvidia, vram, inference chip, ai chip, npu, tensor core, کارت گرافیک, پردازنده گرافیکی"),
    },
    "Science": {
        "_": _t("science, scientific, scientist, scientists, experiment, theory, hypothesis, discovery, علم, علمی, دانشمند, دانشمندان, نظریه, فرضیه"),
        "Physics": _t("physics, quantum, qubits, qubit, superposition, spacetime, event horizon, quantum computers, relativity, particle, gravity, photon, electron, magnetic field, thermodynamics, entropy, فیزیک, کوانتوم, گرانش, نسبیت, ذره, آنتروپی"),
        "Chemistry": _t("chemistry, chemical, molecule, molecules, reaction, compound, atom, atoms, element, periodic table, شیمی, مولکول, اتم, واکنش شیمیایی"),
        "Biology": _t("biology, cell, cells, dna, gene, genes, protein, evolution, organism, bacteria, virus, زیست شناسی, سلول, ژن, تکامل, باکتری"),
        "Astronomy": _t("astronomy, planet, planets, galaxy, black hole, telescope, universe, cosmos, nasa, star, stars, نجوم, سیاره, کهکشان, سیاهچاله, کیهان"),
        "Earth Science": _t("climate, geology, earthquake, volcano, ocean, atmosphere, weather system, اقلیم, زمین شناسی, زلزله"),
        "Mathematics": _t("mathematics, math, theorem, proof, equation, calculus, geometry, probability, prime numbers, ریاضی, معادله, قضیه, احتمال, هندسه"),
    },
    "Engineering": {
        "_": _t("engineering, engineer, engineers, design tolerance, prototype, specification, load, stress, مهندسی, مهندس, طراحی مهندسی"),
        "Mechanical Engineering": _t("mechanical, gearbox, gear, bearing, shaft, torque, hydraulic, pneumatic, cad, cnc, machining, vibration, استحکام, مکانیک, چرخ دنده, یاتاقان, گشتاور, هیدرولیک"),
        "Electrical Engineering": _t("electrical, voltage, current, three phase, transformer, motor, power grid, circuit breaker, wiring, kilowatt, برق, ولتاژ, جریان الکتریکی, موتور الکتریکی, سه فاز, کابل کشی"),
        "Control Systems": _t("control system, control systems, pid, feedback loop, setpoint, controller, stability, transfer function, کنترل, سیستم کنترل, حلقه فیدبک"),
        "Fault Detection": _t("fault detection, fault diagnosis, diagnostics, root cause, failure analysis, predictive maintenance, anomaly detection, troubleshooting, عیب یابی, تشخیص خطا, تحلیل خرابی, نگهداری پیش بینانه"),
        "Embedded Systems": _t("embedded, firmware, rtos, microcontroller firmware, bare metal, interrupt, i2c, spi, uart, سیستم نهفته, فریمور"),
        "Structural Engineering": _t("structure, structural, beam, bridge, concrete, steel frame, foundation, سازه, پل, بتن"),
    },
    "Technology": {
        "_": _t("technology, tech, gadget, gadgets, device, devices, innovation, software, hardware, app, apps, فناوری, تکنولوژی, دستگاه, نوآوری, نرم افزار, سخت افزار"),
        "Consumer Tech": _t("iphone, android, smartphone, laptop, headphones, smartwatch, camera, tablet, گوشی, لپ تاپ, ساعت هوشمند"),
        "Cloud and Infrastructure": _t("cloud, server, servers, kubernetes, docker, devops, database, aws, azure, latency, سرور, ابر, دیتابیس, زیرساخت"),
        "Cybersecurity": _t("security, hacker, hacking, encryption, vulnerability, malware, phishing, firewall, امنیت, هکر, رمزنگاری, آسیب پذیری"),
        "Emerging Tech": _t("blockchain, quantum computing, 5g, ar, vr, augmented reality, virtual reality, metaverse, واقعیت افزوده, واقعیت مجازی"),
    },
    "Robotics": {
        "_": _t("robot, robots, robotics, robotic, ربات, رباتیک, ربات ها"),
        "Manipulators": _t("robot arm, robotic arm, manipulator, gripper, end effector, inverse kinematics, بازوی رباتیک, گریپر"),
        "Mobile Robots": _t("mobile robot, rover, drone, drones, quadcopter, autonomous vehicle, slam, navigation, lidar, ربات متحرک, پهپاد"),
        "Humanoid Robots": _t("humanoid, humanoids, bipedal, legged robot, atlas, optimus, ربات انسان نما, انسان نما"),
        "Robot Control and Perception": _t("servo, servos, actuator, actuators, stepper, motion planning, ros, kinematics, perception, سروو, عملگر, موتور پله ای"),
    },
    "HVAC": {
        "_": _t("hvac, air conditioning, air conditioner, heating, ventilation, cooling, refrigeration, تهویه مطبوع, تهویه, سرمایش, گرمایش, کولر, تبرید"),
        "Refrigeration Cycle": _t("refrigerant, refrigerants, evaporator, condenser, expansion valve, superheat, subcooling, r410a, r32, r22, r134a, gas charge, مبرد, گاز مبرد, اواپراتور, کندانسور, شیر انبساط, سوپرهیت"),
        "Compressors": _t("compressor, compressors, scroll compressor, rotary compressor, inverter compressor, compressor failure, کمپرسور, کمپرسور اسکرال"),
        "Heat Pumps": _t("heat pump, heat pumps, cop, seer, defrost, reversing valve, پمپ حرارتی, دیفراست"),
        "Airflow and Ducting": _t("duct, ducts, ductwork, airflow, cfm, static pressure, damper, blower, filter, داکت, جریان هوا, فشار استاتیک, دمپر"),
        "HVAC Controls": _t("thermostat, thermostats, setpoint control, zoning, vfd, variable speed, building automation, ترموستات, کنترل دما"),
        "HVAC Troubleshooting": _t("hvac troubleshooting, not cooling, ice on coil, short cycling, low pressure, high pressure, pressure readings, service technician, تعمیر کولر, عیب یابی کولر, کولر خنک نمی کند, تکنسین"),
        "Chillers and Systems": _t("chiller, chillers, vrf, vrv, cooling tower, boiler, air handler, ahu, چیلر, برج خنک کننده, دیگ بخار"),
    },
    "Programming": {
        "_": _t("programming, coding, code, developer, developers, software engineer, function, variable, bug, debugging, برنامه نویسی, کد, توسعه دهنده, باگ"),
        "Python": _t("python, pip, numpy, pandas, django, flask, fastapi, jupyter, پایتون"),
        "Web Development": _t("javascript, typescript, react, html, css, frontend, backend, node, api, rest, web app, جاوا اسکریپت, فرانت اند, بک اند"),
        "Systems Programming": _t("rust, c++, assembly, kernel, memory safety, compiler, pointer, linux kernel, کامپایلر, هسته لینوکس"),
        "Software Practice": _t("git, github, unit test, refactoring, code review, clean code, design pattern, algorithms, data structures, الگوریتم, ساختار داده, گیت"),
    },
    "Research": {
        "_": _t("research, researchers, study, studies, peer reviewed, journal, publication, findings, university, laboratory, lab, پژوهش, پژوهشگران, تحقیق, مقاله علمی, دانشگاه, آزمایشگاه, یافته ها"),
        "Research Methods": _t("methodology, sample size, control group, randomized, statistical significance, p value, replication, روش تحقیق, گروه کنترل, معنی داری آماری"),
        "Research Announcements": _t("new paper, new study, published in, researchers found, researchers at, breakthrough, مقاله جدید, مطالعه جدید, دستاورد"),
    },
    "Electronics": {
        "_": _t("electronics, electronic, circuit, circuits, component, components, pcb, solder, soldering, الکترونیک, مدار, قطعه, لحیم کاری, برد مدار"),
        "Microcontrollers": _t("arduino, esp32, esp8266, raspberry pi, stm32, pico, microcontroller, microcontrollers, gpio, آردوینو, میکروکنترلر, رزبری پای"),
        "Sensors": _t("sensor, sensors, thermistor, ultrasonic, accelerometer, gyroscope, adc, load cell, سنسور, حسگر, ترمیستور"),
        "Analog and Power Electronics": _t("resistor, capacitor, inductor, transistor, mosfet, diode, op amp, buck converter, power supply, regulator, مقاومت, خازن, ترانزیستور, دیود, منبع تغذیه"),
        "PCB Design": _t("pcb design, schematic, kicad, gerber, trace, footprint, layout, طراحی پی سی بی, شماتیک"),
    },
    "Automation": {
        "_": _t("automation, automate, automated, automatic control, اتوماسیون, خودکار, خودکارسازی"),
        "Industrial Automation": _t("plc, scada, hmi, ladder logic, industrial automation, fieldbus, modbus, profinet, پی ال سی, اتوماسیون صنعتی, کنترل صنعتی"),
        "Home Automation": _t("home automation, smart home, home assistant, zigbee, matter, iot, خانه هوشمند, اینترنت اشیا"),
        "Workflow Automation": _t("workflow, zapier, n8n, make.com, no code, no-code, pipeline automation, scripting, اتوماسیون گردش کار"),
    },
    "Education": {
        "_": _t("learn, learning, tutorial, lesson, lessons, course, explained, explain, teach, teaching, student, students, beginner, education, آموزش, یادگیری, درس, دوره, مبتدی, توضیح, مدرس, دانشجو"),
        "Study Skills": _t("study tips, how to study, memorization, exam, exams, note taking, روش مطالعه, امتحان"),
        "Skill Tutorials": _t("learning to code, learn to code, build small projects, step by step, how to, guide, walkthrough, for beginners, crash course, قدم به قدم, راهنمای, آموزش گام به گام"),
    },
    "Business": {
        "_": _t("business, startup, startups, company, companies, entrepreneur, entrepreneurs, customers, customer, revenue, profit, scale, کسب و کار, استارتاپ, شرکت, کارآفرین, مشتری, درآمد, سود"),
        "Entrepreneurship": _t("pricing, prices, offer, margins, clients, employees, million dollar, scale a business, founder, founders, side hustle, bootstrapped, launch a business, business model, offer, pricing, بنیانگذار, مدل کسب و کار"),
        "Management": _t("management, leadership, team, hiring, culture, operations, kpi, okr, مدیریت, رهبری, استخدام"),
        "Sales": _t("sales, closing, lead, leads, pipeline, cold outreach, conversion, upsell, فروش, مشتری بالقوه, نرخ تبدیل"),
    },
    "Marketing": {
        "_": _t("marketing, brand, branding, advertising, ads, audience, content strategy, بازاریابی, برند, تبلیغات, مخاطب"),
        "Social Media": _t("instagram, reels, followers, algorithm, engagement, hashtags, viral, creator, content creator, tiktok, youtube channel, اینستاگرام, ریلز, فالوور, الگوریتم اینستاگرام, تولید محتوا, وایرال"),
        "Growth and Funnels": _t("funnel, landing page, seo, newsletter, email list, lead magnet, ab testing, a/b test, سئو, قیف فروش, خبرنامه"),
    },
    "Finance": {
        "_": _t("finance, financial, money, investing, investment, investor, stock, stocks, market, markets, wealth, budget, سرمایه گذاری, پول, بورس, سهام, بازار, ثروت, بودجه"),
        "Personal Finance": _t("money, wealthy, wealth, income, afford, expensive, real estate, million dollars, savings, debt, credit score, mortgage, retirement, emergency fund, پس انداز, بدهی, وام"),
        "Crypto": _t("bitcoin, ethereum, crypto, cryptocurrency, defi, altcoin, wallet, ارز دیجیتال, بیت کوین, اتریوم"),
        "Economy": _t("inflation, interest rate, recession, gdp, central bank, economy, تورم, نرخ بهره, رکود, اقتصاد"),
    },
    "Psychology": {
        "_": _t("psychology, psychological, mind, mental, behavior, behaviour, brain, emotion, emotions, cognitive, روانشناسی, ذهن, رفتار, مغز, احساسات, شناختی"),
        "Cognitive Science": _t("belief, beliefs, subconscious, identity, thought patterns, neuroscience, consciousness, meditation, neurological, nervous system, memory, attention, bias, cognitive bias, perception, decision making, habit formation, حافظه, توجه, سوگیری شناختی"),
        "Mental Health": _t("anxiety, depression, therapy, stress, burnout, trauma, اضطراب, افسردگی, درمان, استرس, فرسودگی"),
    },
    "Health": {
        "_": _t("health, healthy, medical, doctor, disease, symptoms, treatment, wellness, سلامت, پزشکی, دکتر, بیماری, علائم, درمان"),
        "Nutrition": _t("glucose, insulin, blood sugar, metabolism, nutrition, diet, protein intake, calories, vitamins, fasting, تغذیه, رژیم غذایی, کالری, ویتامین"),
        "Fitness": _t("workout, exercise, gym, training plan, muscle, cardio, strength, تمرین, ورزش, باشگاه, عضله"),
        "Sleep and Recovery": _t("sleep, insomnia, circadian, recovery, melatonin, خواب, بی خوابی"),
    },
    "Motivation": {
        "_": _t("motivation, motivated, inspire, inspiration, success, discipline, mindset, goals, never give up, hustle, انگیزه, موفقیت, نظم, ذهنیت, هدف, تسلیم نشو"),
        "Mindset": _t("sacrifice, extraordinary, ordinary people, comfortable, purpose, passion, grind, level up, self improvement, vision, growth mindset, self belief, resilience, consistency, comfort zone, ذهنیت رشد, پشتکار"),
        "Productivity": _t("productivity, time management, focus, deep work, routine, to do list, بهره وری, مدیریت زمان, تمرکز"),
    },
    "Entertainment": {
        "_": _t("funny, comedy, joke, jokes, meme, memes, prank, movie, movies, film, series, music, song, game, gaming, gamer, خنده دار, کمدی, شوخی, فیلم, سریال, موسیقی, بازی"),
        "Humor": _t("hilarious, lol, roast, parody, skit, طنز, پارودی"),
        "Media and Gaming": _t("trailer, gameplay, streamer, celebrity, concert, تریلر, گیم پلی"),
    },
    "Lifestyle": {
        "_": _t("lifestyle, daily routine, travel, trip, vacation, cooking, recipe, food, fashion, outfit, home decor, skincare, سبک زندگی, سفر, آشپزی, دستور پخت, غذا, مد, دکوراسیون"),
        "Food": _t("recipe, ingredients, bake, baking, restaurant, chef, kitchen, دستور پخت, مواد لازم, آشپز"),
        "Travel": _t("destination, hotel, flight, itinerary, tourist, passport, مقصد, هتل, پرواز, گردشگر"),
        "Fashion and Beauty": _t("makeup, fashion, style, hairstyle, perfume, آرایش, مد, عطر"),
    },
    "News": {
        "_": _t("breaking news, news, announced, announcement, just released, reported, headline, update, خبر, اخبار, اعلام کرد, گزارش شده, فوری, بروزرسانی"),
        "Tech News": _t("launches, unveiled, release date, keynote, ceo said, acquisition, layoffs, رونمایی, عرضه, خرید شرکت"),
        "World News": _t("government, election, president, war, sanctions, parliament, دولت, انتخابات, رئیس جمهور, جنگ, تحریم"),
    },
    "Other": {
        "_": _t("match, coach, team played, scored, league, draw, football, soccer, basketball, tennis, olympics, weather, horoscope, astrology, car review, real estate, pets, dog, cat, فوتبال, بسکتبال, طالع بینی, ماشین, املاک, حیوانات"),
    },
}
PRIMARY_CATEGORIES = list(TAXONOMY) + ["Unknown"]
ENGINEERING_FAMILY = {"Engineering", "HVAC", "Robotics", "Electronics", "Automation"}
_LANG_NOTE = "Persian coverage is smaller than English; see the classification evaluation report for per-language limits."


_override: dict | None = None


def set_override(ext: dict | None) -> None:
    """Evaluate a candidate lexicon extension without promoting it (None restores the active extension)."""
    global _override
    _override = ext


def _extension() -> dict[str, dict[str, list[str]]]:
    """Promoted lexicon extensions {primary: {sub: [terms]}} from the learning pipeline (empty when none are active)."""
    if _override is not None:
        return {k: {s: [T.normalize(t) for t in ts] for s, ts in v.items()} for k, v in _override.items()}
    try:
        from .ilie_cx_learning import active_taxonomy_extension
        return active_taxonomy_extension()
    except Exception:
        return {}


_cache: dict = {}


def _index() -> tuple[dict[str, list[tuple[str, str, int]]], str]:
    ext = _extension()
    sig = hashlib.sha256(json.dumps([TAXONOMY, ext], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:8]
    if _cache.get("sig") == sig:
        return _cache["idx"], sig
    idx: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
    for prim, subs in list(TAXONOMY.items()) + list(ext.items()):
        for sub, terms in subs.items():
            for term in terms:
                w = 1 if sub == "_" else 2
                if " " in term:
                    w += 1                                           # phrases are more specific than single words
                idx[term].append((prim, sub, w))
    _cache.update(sig=sig, idx=idx)
    return idx, sig


def taxonomy_version() -> str:
    return f"{TAXONOMY_VERSION_BASE}+{_index()[1]}"


def classify(text: str | None, raw_text: str | None = None) -> dict:
    """Multi-label classification of one text. Always returns the full result shape; unavailable parts are null/empty."""
    idx, _ = _index()
    toks = T.tokens(text)
    ctoks = [w for w in toks if not T.is_stop(w)]
    base = {"taxonomy_version": taxonomy_version(), "method": "rule_based_lexicon", "language_script": T.script_of(text),
            "primary_topic": "Unknown", "primary_path": None, "secondary_topics": [], "subtopics": [], "technical_terms": [],
            "keywords": [], "key_phrases": [], "named_technical_concepts": [], "evidence_strength": "none", "confidence": 0.0,
            "uncertainty": 1.0, "matched_terms": 0, "word_count": len(toks), "scores": {}}
    if len(ctoks) < 4:
        base["note"] = "too little text to classify"
        return base
    grams = Counter(toks)
    for n in (2, 3):
        grams.update(T.ngrams(toks, n))
    score: dict[str, float] = defaultdict(float)
    sub_score: dict[tuple[str, str], float] = defaultdict(float)
    terms_hit: dict[str, set] = defaultdict(set)
    named = []
    for g, cnt in grams.items():
        for prim, sub, w in idx.get(g, ()):
            gain = w * (1 + 0.25 * min(cnt - 1, 4))                  # repeats help a little but cannot dominate
            score[prim] += gain
            terms_hit[prim].add(g)
            if sub != "_":
                sub_score[(prim, sub)] += gain
            if " " in g and g not in named:
                named.append(g)
    ranked = sorted(score.items(), key=lambda kv: -kv[1])
    base["keywords"] = T.keywords(text, 10)
    base["key_phrases"] = T.key_phrases(text, 6)
    base["technical_terms"] = sorted({*T.technical_tokens(raw_text or ""), *[t for p in terms_hit for t in terms_hit[p] if " " not in t]})[:25]
    base["named_technical_concepts"] = named[:12]
    base["scores"] = {k: round(v, 2) for k, v in ranked[:6]}
    if not ranked:
        base["note"] = "no taxonomy evidence in the text"
        return base
    top, top_s = ranked[0]
    second_s = ranked[1][1] if len(ranked) > 1 else 0.0
    n_terms = len(terms_hit[top])
    margin = (top_s - second_s) / top_s if top_s else 0.0
    # engineering-family categories overlap by design: a close runner-up inside the family is a secondary label, not a tie
    related = len(ranked) > 1 and ranked[0][0] in ENGINEERING_FAMILY and ranked[1][0] in ENGINEERING_FAMILY
    base["matched_terms"] = n_terms
    if top_s < 3 or n_terms < 2 and top_s < 4 or (margin < 0.15 and not related and top_s < 8):
        base["uncertainty"] = round(1 - min(0.5, top_s / 10), 2)
        base["confidence"] = round(min(0.5, top_s / 10), 2)
        base["secondary_topics"] = [k for k, v in ranked[:3] if v >= 2]
        base["evidence_strength"] = "weak"
        base["note"] = "evidence below the classification threshold; reported as Unknown"
        return base
    conf = round(min(0.97, 0.45 + 0.35 * margin + 0.04 * min(n_terms, 5)), 2)
    subs = sorted(((s, v) for (p, s), v in sub_score.items() if p == top), key=lambda x: -x[1])
    base.update(primary_topic=top, primary_path=f"{top} > {subs[0][0]}" if subs else top,
                subtopics=[f"{top} > {s}" for s, _ in subs[:3]],
                secondary_topics=[k for k, v in ranked[1:4] if v >= max(3, 0.35 * top_s)],
                confidence=conf, uncertainty=round(1 - conf, 2),
                evidence_strength="strong" if n_terms >= 4 and top_s >= 8 else ("moderate" if n_terms >= 2 and top_s >= 4 else "weak"))
    if top in ENGINEERING_FAMILY:
        base["domain_family"] = "Engineering family"
    return base


def labels_for_eval(res: dict) -> set[str]:
    """Set of predicted primary labels used by the evaluation (primary + strong secondaries)."""
    if res["primary_topic"] == "Unknown":
        return {"Unknown"}
    return {res["primary_topic"], *res["secondary_topics"][:1]} if res["confidence"] < 0.6 else {res["primary_topic"]}


def term_category(term: str) -> str | None:
    """Primary category of a single lexicon term/phrase (used for hashtags); None when the term is not in the lexicon."""
    hits = _index()[0].get(T.normalize(term).replace("_", " "))
    if not hits:
        return None
    best = max(hits, key=lambda h: h[2])
    return best[0]
