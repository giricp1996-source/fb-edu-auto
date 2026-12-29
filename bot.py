import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import requests
from google import genai
from google.genai import types

# ==============================================================================
# १. आधारभूत कन्फिगरेसन र सुरक्षित URL संरचना
# ==============================================================================

GEMINI_API_KEY: str = os.environ.get("GEMINI_API_KEY", "").strip()
FB_PAGE_ID: str = os.environ.get("FB_PAGE_ID", "").strip()
FB_PAGE_TOKEN: str = os.environ.get("FB_PAGE_TOKEN", "").strip()
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
GRAPH_VERSION: str = os.getenv("GRAPH_VERSION", "v26.0").strip()
SLOT: str = os.getenv("SLOT", "AUTO").strip()

GRAPH_BASE: str = "https://" + "graph." + "facebook.com" + "/" + GRAPH_VERSION
GOOGLE_NEWS_RSS: str = "https://" + "news." + "google.com" + "/rss/search"
NEPAL_TZ: ZoneInfo = ZoneInfo("Asia/Kathmandu")

DB_PATH: Path = Path("education_auto.db")
STATE_FILE: Path = Path("state.json")
CONTENT_PLAN_FILE: Path = Path("content_plan.json")

MAX_GENERATION_ATTEMPTS: int = 4
SIMILARITY_THRESHOLD: float = 0.42
HEADLINE_SIMILARITY_THRESHOLD: float = 0.50
DAILY_POST_TARGET: int = 7
REQUEST_TIMEOUT_SECONDS: int = 25

# ==============================================================================
# २. दैनिक ७ निश्चित समय तालिका (नेपाल मानक समय: Asia/Kathmandu, UTC+05:45)
# ==============================================================================

DAILY_SLOTS: dict[str, dict[str, Any]] = {
    "06:00": {
        "label": "बिहानी शैक्षिक प्रेरणा र चिन्तन",
        "mode": "evergreen",
        "format": "प्रेरणादायी ज्ञान पोस्ट",
        "min_words": 75,
        "max_words": 120,
        "topic_ids": [5, 19, 24, 30],
    },
    "08:05": {
        "label": "नेपालको शिक्षा समाचार र आधिकारिक अपडेट",
        "mode": "news",
        "format": "प्रमाणित शिक्षा समाचार सार",
        "min_words": 95,
        "max_words": 150,
        "topic_ids": [1, 9, 11, 21, 27],
    },
    "10:05": {
        "label": "आधुनिक शिक्षण विधि र कक्षाकोठा अभ्यास",
        "mode": "evergreen",
        "format": "समस्या र समाधान (Problem vs Solution)",
        "min_words": 120,
        "max_words": 180,
        "topic_ids": [2, 14, 16, 17, 25],
    },
    "12:10": {
        "label": "विद्यार्थी सिकाइ सीप र परीक्षा तयारी",
        "mode": "evergreen",
        "format": "चरणबद्ध व्यावहारिक मार्गदर्शिका",
        "min_words": 110,
        "max_words": 170,
        "topic_ids": [4, 6, 8, 20, 26],
    },
    "14:10": {
        "label": "विज्ञान, प्रविधि र शिक्षामा कृत्रिम बुद्धिमत्ता (AI)",
        "mode": "evergreen",
        "format": "प्रविधि र प्रयोगात्मक ज्ञान पोस्ट",
        "min_words": 110,
        "max_words": 165,
        "topic_ids": [7, 18, 22, 28],
    },
    "16:15": {
        "label": "शिक्षक पेसागत विकास र शैक्षिक अनुसन्धान",
        "mode": "evergreen",
        "format": "अनुसन्धानमा आधारित विश्लेषण",
        "min_words": 120,
        "max_words": 185,
        "topic_ids": [3, 12, 13, 23, 29],
    },
    "18:15": {
        "label": "अभिभावक शिक्षा, समाज र प्रमाणित शैक्षिक प्रश्नोत्तर (Quiz)",
        "mode": "quiz",
        "format": "बहुवैकल्पिक शैक्षिक प्रश्नोत्तर (Quiz)",
        "min_words": 90,
        "max_words": 145,
        "topic_ids": [10, 15, 19, 26, 30],
    },
}

# ==============================================================================
# ३. शिक्षा सम्बन्धी ३० विस्तृत शीर्षक (पालैपालो घुम्ने र कहिल्यै नदोहोरिने)
# ==============================================================================

THIRTY_EDUCATION_TOPICS: list[dict[str, Any]] = [
    {
        "id": 1,
        "title": "नेपालको शिक्षा समाचार र नीतिगत अपडेट",
        "focus": "मन्त्रालय, बोर्ड, आयोग र विश्वविद्यालयका प्रमाणित सूचना तथा शैक्षिक परिवर्तन",
        "example_hint": "सामुदायिक र संस्थागत विद्यालयका शिक्षक तथा विद्यार्थीमा पर्ने व्यावहारिक असर",
        "keywords": ["शिक्षा नीति", "पाठ्यक्रम", "परीक्षा", "सूचना"],
    },
    {
        "id": 2,
        "title": "आधुनिक विद्यार्थी-केन्द्रित शिक्षण विधि",
        "focus": "परियोजना कार्य (Project-Based Learning), समस्या समाधान र खोज विधि",
        "example_hint": "कक्षा ७ वा ८ को विज्ञान वा सामाजिक विषयमा सानो समूह परियोजना",
        "keywords": ["शिक्षण विधि", "समूह कार्य", "परियोजना", "सहभागिता"],
    },
    {
        "id": 3,
        "title": "शिक्षकको निरन्तर पेसागत विकास",
        "focus": "आत्ममूल्याङ्कन, सहकर्मी अवलोकन, पाठयोजना सुधार र शिक्षण नैतिकता",
        "example_hint": "हप्ताको एक दिन सहकर्मी शिक्षकबीच कक्षाकोठाको अनुभव आदानप्रदान",
        "keywords": ["शिक्षक विकास", "पाठयोजना", "अवलोकन", "नैतिकता"],
    },
    {
        "id": 4,
        "title": "विद्यार्थीका लागि प्रभावकारी अध्ययन सीप",
        "focus": "सक्रिय स्मरण (Active Recall), अन्तरालित पुनरावृत्ति र सफा नोट निर्माण",
        "example_hint": "पाठ घोक्नुको सट्टा आफ्नै शब्दमा ५ मुख्य बुँदा लेख्ने अभ्यास",
        "keywords": ["अध्ययन सीप", "स्मरण", "नोट", "पुनरावृत्ति"],
    },
    {
        "id": 5,
        "title": "शिक्षक र विद्यार्थीका लागि सकारात्मक प्रेरणा",
        "focus": "निरन्तर प्रयास, धैर्य, अनुशासन र असफलताबाट सिक्ने मानसिकता",
        "example_hint": "कठिन विषयमा पछाडि परेको विद्यार्थीलाई सानो लक्ष्य दिएर हौसला बढाउने तरिका",
        "keywords": ["प्रेरणा", "धैर्य", "अनुशासन", "प्रयास"],
    },
    {
        "id": 6,
        "title": "विषयगत सरल सिकाइ: विज्ञान, गणित र भाषा",
        "focus": "दैनिक जीवनका उदाहरणबाट कठिन अवधारणा सरल बनाउने उपाय",
        "example_hint": "भान्सा र विद्यालयको आँगनका सामग्रीबाट गणित र विज्ञान बुझाउने अभ्यास",
        "keywords": ["विज्ञान", "गणित", "नेपाली भाषा", "अभ्यास"],
    },
    {
        "id": 7,
        "title": "शिक्षामा कृत्रिम बुद्धिमत्ता (AI) को जिम्मेवार प्रयोग",
        "focus": "पाठयोजना, अभ्यास प्रश्न र व्याख्या तयार गर्दा AI को नैतिक उपयोग",
        "example_hint": "शिक्षकले AI बाट मस्यौदा बनाएर आफैं तथ्य जाँच गरी कक्षामा प्रयोग गर्ने तरिका",
        "keywords": ["कृत्रिम बुद्धिमत्ता", "डिजिटल शिक्षा", "नैतिक प्रयोग", "पाठयोजना"],
    },
    {
        "id": 8,
        "title": "परीक्षा प्रणाली र निर्माणात्मक मूल्याङ्कन",
        "focus": "निर्माणात्मक (Formative) र योगात्मक (Summative) मूल्याङ्कनको सन्तुलन",
        "example_hint": "अन्तिम परीक्षा कुर्नुपूर्व प्रत्येक पाठको अन्त्यमा छोटो मौखिक जाँच",
        "keywords": ["मूल्याङ्कन", "परीक्षा", "पृष्ठपोषण", "सिकाइ उपलब्धि"],
    },
    {
        "id": 9,
        "title": "नेपालको विद्यालय शिक्षा प्रणाली र सुधारका बाटा",
        "focus": "सामुदायिक विद्यालयको सबलीकरण, स्थानीय तहको भूमिका र सिकाइ गुणस्तर",
        "example_hint": "विद्यालय व्यवस्थापन समिति, शिक्षक र अभिभावकको त्रिकोणात्मक सहकार्य",
        "keywords": ["सामुदायिक विद्यालय", "गुणस्तर", "स्थानीय तह", "सुधार"],
    },
    {
        "id": 10,
        "title": "सकारात्मक अभिभावकत्व र घरको सिकाइ वातावरण",
        "focus": "बालबालिकासँग आत्मीय संवाद, तुलना नगर्ने बानी र नियमित पढ्ने समय",
        "example_hint": "बेलुका २० मिनेट मोबाइल टाढा राखेर छोराछोरीसँग विद्यालयको दिनबारे कुराकानी",
        "keywords": ["अभिभावक", "घरको वातावरण", "संवाद", "बालबालिका"],
    },
    {
        "id": 11,
        "title": "शिक्षक सेवा तयारी र शैक्षिक वृत्तिविकास",
        "focus": "पाठ्यक्रमको गहिरो अध्ययन, समय व्यवस्थापन र वस्तुनिष्ठ/विषयगत अभ्यास",
        "example_hint": "दैनिक १ घण्टा शिक्षा ऐन-नियम र शिक्षण सिकाइका आधारभूत सिद्धान्तको पुनरावृत्ति",
        "keywords": ["शिक्षक सेवा", "अध्यापन अनुमतिपत्र", "तयारी", "करियर"],
    },
    {
        "id": 12,
        "title": "बाल मनोविज्ञान र भावनात्मक सुरक्षा",
        "focus": "डरमुक्त कक्षाकोठा, आत्मविश्वास निर्माण र उमेरअनुसारको व्यवहार बुझाइ",
        "example_hint": "गलत उत्तर दिँदा गाली गर्नुको सट्टा सोच्ने प्रक्रियाको प्रशंसा गर्ने बानी",
        "keywords": ["बाल मनोविज्ञान", "आत्मविश्वास", "डरमुक्त कक्षा", "भावना"],
    },
    {
        "id": 13,
        "title": "समावेशी शिक्षा र विविध सिकाइ आवश्यकता",
        "focus": "अपाङ्गता भएका, भाषिक विविधता भएका र ढिलो सिक्ने बालबालिकाको सहभागिता",
        "example_hint": "दृश्य, श्रव्य र स्पर्श सामग्री मिसाएर सबै विद्यार्थीलाई एउटै पाठमा जोड्ने उपाय",
        "keywords": ["समावेशी शिक्षा", "समान अवसर", "विविधता", "सहभागिता"],
    },
    {
        "id": 14,
        "title": "शिक्षकको कार्यमूलक अनुसन्धान (Action Research)",
        "focus": "कक्षाकोठाको वास्तविक समस्या पहिचान, सानो प्रयोग र सुधारको अभिलेखीकरण",
        "example_hint": "विद्यार्थीको लेखाइ शुद्धता सुधार गर्न ४ हप्ते अभ्यास योजना र नतिजा तुलना",
        "keywords": ["कार्यमूलक अनुसन्धान", "कक्षाकोठा", "समस्या पहिचान", "सुधार"],
    },
    {
        "id": 15,
        "title": "विश्वका शिक्षा प्रणाली र प्रमाणित शैक्षिक तथ्य",
        "focus": "अन्तर्राष्ट्रिय सिकाइ अभ्यासबाट नेपालको परिवेशमा मिल्ने व्यावहारिक पाठ",
        "example_hint": "पढाइबीच छोटो विश्राम र खेलले एकाग्रता बढाउने प्रमाणित शैक्षिक अभ्यास",
        "keywords": ["विश्व शिक्षा", "अनुसन्धान", "एकाग्रता", "तुलना"],
    },
    {
        "id": 16,
        "title": "प्रभावकारी कक्षाकोठा व्यवस्थापन र सकारात्मक अनुशासन",
        "focus": "दण्डरहित नियम निर्माण, समयको सदुपयोग र विद्यार्थीको सक्रिय संलग्नता",
        "example_hint": "शैक्षिक सत्रको सुरुमै विद्यार्थीसँगै मिलेर कक्षाका ५ स्पष्ट आचारसंहिता बनाउने",
        "keywords": ["कक्षा व्यवस्थापन", "सकारात्मक अनुशासन", "नियम", "समय"],
    },
    {
        "id": 17,
        "title": "प्रश्न सोध्ने कला र आलोचनात्मक चिन्तन",
        "focus": "खुला प्रश्न (Open-ended Questions), तर्क शक्ति र तथ्य जाँच्ने बानी",
        "example_hint": "'हो वा होइन' को सट्टा 'किन र कसरी' बाट सुरु हुने प्रश्न कक्षामा सोध्ने अभ्यास",
        "keywords": ["आलोचनात्मक चिन्तन", "खुला प्रश्न", "तर्क", "जिज्ञासा"],
    },
    {
        "id": 18,
        "title": "डिजिटल साक्षरता र अनलाइन बाल सुरक्षा",
        "focus": "सही सूचना पहिचान, स्क्रिन समयको सन्तुलन र सुरक्षित इन्टरनेट प्रयोग",
        "example_hint": "सामाजिक सञ्जालमा देखिएको कुनै समाचार पत्याउनुअघि आधिकारिक स्रोत जाँच्ने बानी",
        "keywords": ["डिजिटल साक्षरता", "अनलाइन सुरक्षा", "सूचना जाँच", "स्क्रिन समय"],
    },
    {
        "id": 19,
        "title": "पठन संस्कृतिको विकास र विद्यालय पुस्तकालय",
        "focus": "पाठ्यपुस्तकबाहिरका कथा, जीवनी र बालसाहित्य पढ्ने नियमित बानी",
        "example_hint": "हरेक शुक्रबार २० मिनेट स्वतन्त्र पठन र १ मिनेट पुस्तक परिचय कार्यक्रम",
        "keywords": ["पठन संस्कृति", "पुस्तकालय", "बालसाहित्य", "अभ्यास"],
    },
    {
        "id": 20,
        "title": "परीक्षाको डर घटाउने र मानसिक सन्तुलन राख्ने उपाय",
        "focus": "पर्याप्त निद्रा, सन्तुलित आहार, गहिरो श्वासप्रश्वास र यथार्थपरक तालिका",
        "example_hint": "परीक्षाको अघिल्लो रात जाग्राम बस्नुको सट्टा मुख्य सूत्र र बुँदा सरसर्ती हेर्ने",
        "keywords": ["परीक्षाको डर", "मानसिक सन्तुलन", "निद्रा", "समय तालिका"],
    },
    {
        "id": 21,
        "title": "स्थानीय पाठ्यक्रम र मातृभाषामा आधारित सिकाइ",
        "focus": "गाउँघरको संस्कृति, पेशा, इतिहास र परिचित भाषाबाट आधारभूत अवधारणा सिकाइ",
        "example_hint": "स्थानीय खेतीपाती, वनस्पति र समुदायका ज्येष्ठ नागरिकको अनुभव कक्षामा जोड्ने",
        "keywords": ["स्थानीय पाठ्यक्रम", "मातृभाषा", "संस्कृति", "समुदाय"],
    },
    {
        "id": 22,
        "title": "प्रयोगात्मक STEM शिक्षा र कम खर्चका शिक्षण सामग्री",
        "focus": "कागज, बोतल, ढुङ्गा र स्थानीय सामग्रीबाट विज्ञान तथा गणितका मोडेल निर्माण",
        "example_hint": "प्रयोगशाला अभावमा पनि कक्षाकोठामै सरल ज्यामितीय र भौतिक नमुना बनाउने विधि",
        "keywords": ["STEM शिक्षा", "प्रयोगात्मक सिकाइ", "शिक्षण सामग्री", "सिर्जनशीलता"],
    },
    {
        "id": 23,
        "title": "विद्यालय नेतृत्व र प्रधानाध्यापकको भूमिका",
        "focus": "सहभागितामूलक निर्णय, शिक्षकलाई हौसला र पारदर्शी शैक्षिक योजना",
        "example_hint": "मासिक बैठकलाई प्रशासनिक गुनासोको सट्टा सिकाइ सुधारको छलफलमा केन्द्रित गर्ने",
        "keywords": ["विद्यालय नेतृत्व", "प्रधानाध्यापक", "पारदर्शिता", "योजना"],
    },
    {
        "id": 24,
        "title": "जीवनोपयोगी सीप, संवाद र सहकार्य",
        "focus": "टोलीमा काम गर्ने कला, अरूको कुरा ध्यानपूर्वक सुन्ने बानी र द्वन्द्व समाधान",
        "example_hint": "कक्षामा जोडी छलफल (Think-Pair-Share) मार्फत लजालु विद्यार्थीलाई बोल्ने अवसर",
        "keywords": ["जीवनोपयोगी सीप", "सञ्चार सीप", "सहकार्य", "टोली कार्य"],
    },
    {
        "id": 25,
        "title": "खेलमा आधारित र आनन्ददायी सिकाइ",
        "focus": "आधारभूत तहमा गीत, कथा, शब्द-खेल र भूमिका निर्वाह (Role Play) को प्रयोग",
        "example_hint": "नेपाली शब्दभण्डार र गणितीय जोड-घटाउ सिकाउन १० मिनेटको समूह खेल",
        "keywords": ["खेलमा आधारित सिकाइ", "आनन्ददायी कक्षा", "कथा", "सिर्जना"],
    },
    {
        "id": 26,
        "title": "नेपाली भाषाको शुद्ध लेखाइ र अभिव्यक्ति कला",
        "focus": "ह्रस्व-दीर्घ, विभक्ति, पदयोग-पदवियोग र स्पष्ट अनुच्छेद लेखनको अभ्यास",
        "example_hint": "दैनिक ५ वाक्य शुद्ध नेपालीमा डायरी लेखेर आफैं पुनरावलोकन गर्ने बानी",
        "keywords": ["शुद्ध नेपाली", "व्याकरण", "लेखन सीप", "अभिव्यक्ति"],
    },
    {
        "id": 27,
        "title": "प्राविधिक तथा व्यावसायिक शिक्षाको महत्त्व",
        "focus": "सीपमूलक तालिम, स्वरोजगार र सैद्धान्तिक ज्ञानसँग श्रमको सम्मान जोड्ने शिक्षा",
        "example_hint": "माध्यमिक तहदेखि नै विद्यार्थीलाई रुचिअनुसार व्यावहारिक सीप चिनाउने पहल",
        "keywords": ["व्यावसायिक शिक्षा", "सीप विकास", "स्वरोजगार", "श्रम सम्मान"],
    },
    {
        "id": 28,
        "title": "हरित विद्यालय, वातावरण र विपद् सचेतना",
        "focus": "फोहोर वर्गीकरण, वृक्षरोपण, पानी संरक्षण र भूकम्प-पहिरो पूर्वतयारी अभ्यास",
        "example_hint": "विद्यालय परिसरमा विद्यार्थी इको-क्लबमार्फत सफाइ र बगैँचा संरक्षण",
        "keywords": ["हरित विद्यालय", "वातावरण शिक्षा", "विपद् सचेतना", "दिगो विकास"],
    },
    {
        "id": 29,
        "title": "शैक्षिक परामर्श र विद्यार्थीको रुचि पहिचान",
        "focus": "अङ्क मात्र नहेरी विद्यार्थीको क्षमता, स्वभाव र दीर्घकालीन लक्ष्य बुझ्ने सहयोग",
        "example_hint": "कक्षा १० र १२ पछि विषय छान्दा दबाबको सट्टा रुचि र अवसरबारे खुला छलफल",
        "keywords": ["शैक्षिक परामर्श", "रुचि पहिचान", "विषय छनोट", "भविष्य"],
    },
    {
        "id": 30,
        "title": "नैतिक शिक्षा, नागरिक चेतना र सामाजिक उत्तरदायित्व",
        "focus": "इमानदारी, सहानुभूति, सार्वजनिक सम्पत्तिको संरक्षण र सामुदायिक सेवा",
        "example_hint": "विद्यालय वरिपरिको सार्वजनिक धारा वा बाटो सफाइमा विद्यार्थीको सचेत सहभागिता",
        "keywords": ["नैतिक शिक्षा", "नागरिक चेतना", "सहानुभूति", "उत्तरदायित्व"],
    },
]

# ==============================================================================
# ४. कडा शुद्ध नेपाली लेखन, तथ्य-सुरक्षा र उत्तर-प्रमाणीकरण निर्देशनहरू
# ==============================================================================

DETAILED_NEPALI_WRITING_RULES: list[str] = [
    "१. तपाईं नेपाल प्रज्ञा प्रतिष्ठानको मानक नेपाली हिज्जे, व्याकरण र शैलीमा दक्ष वरिष्ठ नेपाली सम्पादक तथा अनुभवी शिक्षक हुनुहुन्छ।",
    "२. प्रत्येक वाक्य शुद्ध, स्वाभाविक, स्पष्ट र मौलिक Unicode नेपालीमा मात्र लेख्नुहोस्; अंग्रेजी वा हिन्दी वाक्यबाट शब्दशः अनुवाद गरेजस्तो कदापि नहोस्।",
    "३. देवनागरी शब्दभित्र कहिल्यै ल्याटिन (जस्तै o, a, e), ग्रीक (जस्तै π, ρ, α, κ), गुरुमुखी (जस्तै ਤ), सिरिलिक, अरबी, चिनियाँ वा अन्य लिपिका अक्षर नमिसाउनुहोस्।",
    "४. ह्रस्व-दीर्घ (इ/ई, उ/ऊ), शिरविन्दु (ं), चन्द्रविन्दु (ँ), हलन्त (्) र पञ्चम वर्णको मानक प्रयोगमा विशेष सतर्क रहनुहोस्।",
    "५. विभक्ति चिह्नहरू (ले, लाई, बाट, द्वारा, मा, को, का, की, सँग, निम्ति) नाम वा सर्वनामसँग प्रचलित मानक नियमअनुसार जोडेर वा स्पष्ट रूपमा लेख्नुहोस्।",
    "६. कर्ता र क्रियापदबीच लिङ्ग, वचन, पुरुष र आदरार्थी तह (तपाईं/हुनुहुन्छ, विद्यार्थीहरू/सिक्छन्, शिक्षकले/सिकाउनुहुन्छ) को संगति पूर्ण रूपमा मिलाउनुहोस्।",
    "७. हिन्दी वा अस्वाभाविक आगन्तुक शब्द (जस्तै जरुरी, सवाल, जवाफ, कोसिस, इस्तेमाल, बेहतर, फायदा, नुकसान, तरीका, मुश्किल) को सट्टा शुद्ध नेपाली शब्द (आवश्यक, प्रश्न, उत्तर, प्रयास, प्रयोग, उत्कृष्ट, लाभ, हानि, उपाय, कठिन) प्रयोग गर्नुहोस्।",
    "८. अंग्रेजी प्राविधिक शब्द अत्यन्त आवश्यक भएमा मात्र एक पटक कोष्ठकभित्र शुद्ध हिज्जेमा राख्नुहोस्; अनावश्यक अंग्रेजी शब्द नथप्नुहोस्।",
    "९. पोस्टको सुरुमा पाठकको जिज्ञासा जगाउने स्पष्ट र आकर्षक शीर्षक राख्नुहोस्।",
    "१०. पहिलो दुई वाक्यमै शिक्षक, विद्यार्थी वा अभिभावकले दैनिक भोग्ने वास्तविक शैक्षिक सन्दर्भ जोड्नुहोस्।",
    "११. मुख्य जानकारी छोटा, पढ्न सजिला अनुच्छेद र ३ देखि ५ वटा ठोस बुँदामा प्रस्तुत गर्नुहोस्।",
    "१२. नेपालको विद्यालय, कक्षाकोठा, परिवार वा स्थानीय परिवेशसँग मिल्ने कम्तीमा एउटा व्यावहारिक उदाहरण अनिवार्य राख्नुहोस्।",
    "१३. एउटा पोस्टमा एउटा मात्र स्पष्ट मुख्य विषय राख्नुहोस्; धेरै विषय मिसाएर पोस्टलाई भद्दा नबनाउनुहोस्।",
    "१४. अन्त्यमा जबर्जस्ती Like वा Share नमागी पाठकलाई आफ्नो अनुभव लेख्न प्रेरित गर्ने एउटा अर्थपूर्ण प्रश्न राख्नुहोस्।",
    "१५. पोस्टको अन्तिम लाइनमा विषयसँग मिल्ने ३ वा ४ वटा मात्र सान्दर्भिक ह्यासट्याग राख्नुहोस्।",
    "१६. स्रोतमा स्पष्ट उल्लेख नभएको कुनै पनि मिति, परीक्षा तालिका, नतिजा, प्रतिशत, ऐनको दफा, रकम वा सरकारी सूचना नम्बर कहिल्यै अनुमान गरेर नलेख्नुहोस्।",
    "१७. अर्को Facebook पेज, पत्रकार वा वेबसाइटको लेख जस्ताको तस्तै नसारिकन मुख्य तथ्य बुझेर आफ्नै मौलिक भाषामा लेख्नुहोस्।",
    "१८. प्रश्नोत्तर (Quiz) बनाउँदा चारवटै विकल्प (A, B, C, D) स्पष्ट, असन्दिग्ध र शैक्षिक दृष्टिले सर्वमान्य हुनुपर्छ; विवादित वा अस्पष्ट प्रश्न कहिल्यै नबनाउनुहोस्।",
    "१९. प्रश्नोत्तरमा दिइएको सही उत्तर र व्याख्या १०० प्रतिशत तथ्यपरक, पाठ्यक्रमसम्मत र प्रश्नसँग पूर्ण मेल खाने हुनुपर्छ।",
    "२०. कुनै तथ्य वा उत्तरमा अलिकति पनि शङ्का भए अनुमान नगरी सर्वमान्य र प्रमाणित शैक्षिक सिद्धान्तमा आधारित सामग्री मात्र छान्नुहोस्।",
    "२१. वाक्यहरू छोटा, लयबद्ध र मोबाइलको सानो स्क्रिनमा तुरुन्त पढ्न सकिने बनाउनुहोस्।",
    "२२. अनावश्यक अतिशयोक्ति, डर देखाउने भाषा वा अपुष्ट दाबी कहिल्यै प्रयोग नगर्नुहोस्।",
    "२३. शिक्षक, विद्यार्थी र अभिभावक सबैप्रति सम्मानजनक र रचनात्मक दृष्टिकोण कायम राख्नुहोस्।",
    "२४. प्रत्येक बुँदामा 'के गर्ने' मात्र होइन, 'कक्षामा वा घरमा कसरी सुरु गर्ने' भन्ने व्यावहारिक संकेत दिनुहोस्।",
    "२५. आउटपुट दिँदा JSON बाहेक अगाडि वा पछाडि कुनै अतिरिक्त भूमिका वा टिप्पणी नलेख्नुहोस्।",
]

SYSTEM_PROMPT: str = "\n".join(DETAILED_NEPALI_WRITING_RULES)

# ==============================================================================
# ५. अक्षर-शुद्धता (Script Filter) र हिन्दी-प्रभावित शब्द सुधार तालिका
# ==============================================================================

ALLOWED_SCRIPT_RE = re.compile(
    r"[^\u0900-\u097FA-Za-z0-9\s.,!?;:'\"()\[\]\-–—/%+#@&|।॥\n\(\r\)\u200c\u200d]"
)
MIXED_SCRIPT_WORD_RE = re.compile(
    r"[\u0900-\u097F]+[A-Za-z]+|[A-Za-z]+[\u0900-\u097F]+"
)
DEVANAGARI_WORD_RE = re.compile(r"[\u0900-\u097F]{2,}")

NEPALI_WORD_NORMALIZATION: dict[str, str] = {
    "जरुरी": "आवश्यक",
    "जरूरी": "आवश्यक",
    "सवाल": "प्रश्न",
    "जवाफ": "उत्तर",
    "जवाब": "उत्तर",
    "कोसिस": "प्रयास",
    "कोशिश": "प्रयास",
    "इस्तेमाल": "प्रयोग",
    "बेहतर": "उत्कृष्ट",
    "फायदा": "लाभ",
    "नुकसान": "हानि",
    "तरीका": "उपाय",
    "मुश्किल": "कठिन",
}

NEPALI_STOPWORDS: set[str] = {
    "र",
    "वा",
    "तर",
    "कि",
    "पनि",
    "तथा",
    "एवं",
    "छ",
    "छन्",
    "हो",
    "हुन्",
    "हुन्छ",
    "गर्न",
    "गर्ने",
    "गरिन्छ",
    "गर्नुहोस्",
    "लागि",
    "बाट",
    "मा",
    "को",
    "का",
    "की",
    "ले",
    "लाई",
    "यो",
    "त्यो",
    "यी",
    "ती",
    "आफ्नो",
    "हाम्रो",
    "सबै",
    "एक",
    "धेरै",
    "कम",
    "भने",
    "हुन",
    "सक्छ",
    "सकिन्छ",
    "अनुसार",
    "माथि",
    "तल",
    "सधैं",
    "आज",
}

DEFAULT_RSS_SOURCES: list[tuple[str, str, str, str]] = [
    (
        "site:moest.gov.np OR site:neb.gov.np OR site:tsc.gov.np OR site:moecdc.gov.np",
        "ne",
        "NP",
        "NP:ne",
    ),
    (
        "site:shikshakmasik.com OR site:edukhabar.com OR site:edusanjal.com OR site:educationsamachar.com.np",
        "ne",
        "NP",
        "NP:ne",
    ),
    (
        "site:khabareducation.com OR site:collegenp.com OR site:educationpati.com OR site:cehrd.gov.np",
        "ne",
        "NP",
        "NP:ne",
    ),
    (
        "Nepal education OR SEE OR NEB OR TSC when:3d",
        "en-US",
        "NP",
        "NP:en",
    ),
]


# ==============================================================================
# ६. SQLite डाटाबेस व्यवस्थापन (स्थायी इतिहास र दोहोरिन नदिने सुरक्षा)
# ==============================================================================


def init_db(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            schedule_date TEXT NOT NULL,
            slot_time TEXT NOT NULL,
            topic_id INTEGER NOT NULL DEFAULT 0,
            category TEXT NOT NULL,
            headline TEXT NOT NULL,
            caption TEXT NOT NULL,
            first_comment TEXT DEFAULT '',
            source_url TEXT DEFAULT '',
            dedup_hash TEXT NOT NULL UNIQUE,
            fb_post_id TEXT DEFAULT '',
            verification_note TEXT DEFAULT '',
            status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT DEFAULT '',
            created_at INTEGER NOT NULL,
            published_at INTEGER,
            UNIQUE(schedule_date, slot_time)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS error_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stage TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    ensure_posts_columns(conn)
    conn.commit()
    return conn


def ensure_posts_columns(conn: sqlite3.Connection) -> None:
    existing_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(posts)").fetchall()
    }
    migrations = [
        ("topic_id", "INTEGER NOT NULL DEFAULT 0"),
        ("first_comment", "TEXT DEFAULT ''"),
        ("verification_note", "TEXT DEFAULT ''"),
    ]
    for col_name, col_def in migrations:
        if col_name not in existing_cols:
            conn.execute(f"ALTER TABLE posts ADD COLUMN {col_name} {col_def}")


def get_meta(conn: sqlite3.Connection, key: str, default: str = "0") -> str:
    row = conn.execute(
        "SELECT value FROM metadata WHERE key = ?",
        (key,),
    ).fetchone()
    return str(row[0]) if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO metadata (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )
    conn.commit()


def log_error(conn: sqlite3.Connection, stage: str, message: str) -> None:
    conn.execute(
        "INSERT INTO error_logs (stage, message, created_at) VALUES (?, ?, ?)",
        (stage, message[:1800], int(time.time())),
    )
    conn.commit()


# ==============================================================================
# ७. ३० शीर्षक पालैपालो छान्ने र दोहोरिन नदिने तर्क
# ==============================================================================


def select_next_topic(
    conn: sqlite3.Connection,
    slot_time: str,
    today_str: str,
) -> dict[str, Any]:
    used_today_rows = conn.execute(
        "SELECT topic_id FROM posts WHERE schedule_date = ? AND status = 'published'",
        (today_str,),
    ).fetchall()
    used_today_ids = {int(r[0]) for r in used_today_rows if r[0]}

    recent_topic_rows = conn.execute(
        "SELECT topic_id FROM posts WHERE status = 'published' ORDER BY id DESC LIMIT 18"
    ).fetchall()
    recent_topic_ids = {int(r[0]) for r in recent_topic_rows if r[0]}

    cursor = int(get_meta(conn, "topic_cursor", "0"))
    total = len(THIRTY_EDUCATION_TOPICS)
    slot_preferred = set(DAILY_SLOTS[slot_time].get("topic_ids", []))

    for offset in range(total):
        idx = (cursor + offset) % total
        topic = THIRTY_EDUCATION_TOPICS[idx]
        tid = int(topic["id"])
        if tid in slot_preferred and tid not in used_today_ids and tid not in recent_topic_ids:
            set_meta(conn, "topic_cursor", str((idx + 1) % total))
            return topic

    for offset in range(total):
        idx = (cursor + offset) % total
        topic = THIRTY_EDUCATION_TOPICS[idx]
        tid = int(topic["id"])
        if tid not in used_today_ids and tid not in recent_topic_ids:
            set_meta(conn, "topic_cursor", str((idx + 1) % total))
            return topic

    for offset in range(total):
        idx = (cursor + offset) % total
        topic = THIRTY_EDUCATION_TOPICS[idx]
        tid = int(topic["id"])
        if tid not in used_today_ids:
            set_meta(conn, "topic_cursor", str((idx + 1) % total))
            return topic

    topic = THIRTY_EDUCATION_TOPICS[cursor % total]
    set_meta(conn, "topic_cursor", str((cursor + 1) % total))
    return topic


def meaningful_nepali_words(text: str) -> set[str]:
    words = DEVANAGARI_WORD_RE.findall(text or "")
    return {w for w in words if w not in NEPALI_STOPWORDS}


def normalize_hash(headline: str, caption: str) -> str:
    tokens = sorted(meaningful_nepali_words(f"{headline} {caption[:240]}"))
    canonical = (
        " ".join(tokens[:40])
        if tokens
        else " ".join((headline + " " + caption).split())
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def is_duplicate_content(
    headline: str,
    caption: str,
    recent_rows: list[tuple[Any, ...]],
) -> tuple[bool, str]:
    new_head_words = meaningful_nepali_words(headline)
    new_body_words = meaningful_nepali_words(f"{headline} {caption[:360]}")
    if not new_body_words:
        return False, ""

    for old_headline, old_caption in recent_rows:
        old_head_words = meaningful_nepali_words(str(old_headline or ""))
        if new_head_words and old_head_words:
            head_overlap = len(new_head_words & old_head_words) / max(
                1, min(len(new_head_words), len(old_head_words))
            )
            if head_overlap >= HEADLINE_SIMILARITY_THRESHOLD:
                return True, f"headline_overlap={head_overlap:.2f}"

        old_body_words = meaningful_nepali_words(
            f"{old_headline or ''} {str(old_caption or '')[:360]}"
        )
        if old_body_words:
            union_size = max(1, len(new_body_words | old_body_words))
            jaccard = len(new_body_words & old_body_words) / union_size
            contain = len(new_body_words & old_body_words) / max(
                1, min(len(new_body_words), len(old_body_words))
            )
            if jaccard >= 0.30 or contain >= SIMILARITY_THRESHOLD:
                return True, f"jaccard={jaccard:.2f},contain={contain:.2f}"

    return False, ""


# ==============================================================================
# ८. प्रमाणित समाचार स्रोत संकलन (सरकारी र स्थापित शिक्षा पोर्टल)
# ==============================================================================


def load_extra_rss_urls() -> list[str]:
    if not CONTENT_PLAN_FILE.exists():
        return []
    try:
        raw = json.loads(CONTENT_PLAN_FILE.read_text(encoding="utf-8"))
        feeds = raw.get("rss_feeds", [])
        if not isinstance(feeds, list):
            return []
        return [
            str(u).strip()
            for u in feeds
            if isinstance(u, str) and "/rss/" in u and u.startswith("https://")
        ]
    except Exception:
        return []


def fetch_verified_news(conn: sqlite3.Connection) -> dict[str, str] | None:
    used_urls = {
        str(row[0])
        for row in conn.execute(
            "SELECT source_url FROM posts WHERE source_url != ''"
        ).fetchall()
    }

    candidate_urls: list[str] = load_extra_rss_urls()
    for query, hl, gl, ceid in DEFAULT_RSS_SOURCES:
        candidate_urls.append(
            f"{GOOGLE_NEWS_RSS}?q={quote_plus(query)}&hl={hl}&gl={gl}&ceid={ceid}"
        )

    for url in candidate_urls:
        try:
            res = requests.get(
                url,
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            if res.status_code != 200:
                continue
            root = ET.fromstring(res.text)
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub_date = (item.findtext("pubDate") or "").strip()
                desc_raw = (item.findtext("description") or "").strip()
                desc = re.sub(r"<[^>]+>", " ", desc_raw)
                desc = " ".join(desc.split())[:900]
                if title and link and link not in used_urls:
                    return {
                        "title": title,
                        "link": link,
                        "pub_date": pub_date,
                        "description": desc,
                    }
        except Exception as exc:
            log_error(conn, "rss_fetch", str(exc))
    return None


# ==============================================================================
# ९. शुद्ध नेपाली लिपि जाँच र शब्द परिमार्जन
# ==============================================================================


def normalize_nepali_vocabulary(text: str) -> str:
    updated = text or ""
    for foreign_word, pure_nepali in NEPALI_WORD_NORMALIZATION.items():
        pattern = re.compile(
            rf"(?<![\u0900-\u097F]){re.escape(foreign_word)}(?![\u0900-\u097F])"
        )
        updated = pattern.sub(pure_nepali, updated)
    return updated


def sanitize_post_fields(post_data: dict[str, Any]) -> dict[str, Any]:
    cleaned = dict(post_data)
    for field in ("headline", "caption", "first_comment"):
        val = str(cleaned.get(field, "") or "").strip()
        val = normalize_nepali_vocabulary(val)
        cleaned[field] = val
    return cleaned


def find_script_glitches(post_data: dict[str, Any]) -> list[str]:
    combined = " ".join(
        str(post_data.get(k, "") or "")
        for k in ("headline", "caption", "first_comment")
    )
    disallowed_chars = ALLOWED_SCRIPT_RE.findall(combined)
    mixed_words = MIXED_SCRIPT_WORD_RE.findall(combined)
    return list(dict.fromkeys(disallowed_chars + mixed_words))


# ==============================================================================
# १०. Gemini ३-चरणीय इन्जिन: निर्माण -> नेपाली सम्पादन -> तथ्य र उत्तर प्रमाणीकरण
# ==============================================================================


def strip_markdown_fence(raw_text: str) -> str:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def parse_json_payload(raw_text: str) -> dict[str, Any]:
    data = json.loads(strip_markdown_fence(raw_text))
    if not isinstance(data, dict) or not str(data.get("caption", "")).strip():
        raise ValueError("Gemini JSON output missing required caption field")
    return data


def generate_nepali_post(
    client: genai.Client,
    slot_cfg: dict[str, Any],
    topic: dict[str, Any],
    recent_headlines: list[str],
    news_item: dict[str, str] | None = None,
) -> dict[str, Any]:
    avoid_block = "\n".join(f"- {h}" for h in recent_headlines[:24]) or "कुनै छैन"
    source_block = ""
    if news_item:
        source_block = (
            "\nप्रमाणित समाचार स्रोत (यही स्रोतमा भएका तथ्य मात्र प्रयोग गर्नुहोस्):\n"
            f"शीर्षक: {news_item['title']}\n"
            f"प्रकाशन मिति: {news_item['pub_date']}\n"
            f"विवरण: {news_item['description']}\n"
            f"लिंक: {news_item['link']}\n"
            "अन्त्यमा स्रोतको नाम/लिंक स्पष्ट उल्लेख गर्नुहोस्।\n"
        )

    quiz_instruction = ""
    if slot_cfg["mode"] == "quiz":
        quiz_instruction = (
            "आजको पोस्ट बहुवैकल्पिक शैक्षिक प्रश्नोत्तर (Quiz) हो। "
            "caption भित्र एउटा १०० प्रतिशत सर्वमान्य, निर्विवाद र पाठ्यक्रमसम्मत प्रश्न र "
            "चार स्पष्ट विकल्प (A, B, C, D) राख्नुहोस्। "
            "सही उत्तर र त्यसको २ वाक्यको प्रमाणित व्याख्या 'first_comment' भित्र मात्र राख्नुहोस्।\n"
        )

    keywords_str = ", ".join(topic["keywords"])
    prompt = (
        f"मुख्य शीर्षक (क्र.सं. {topic['id']}/30): {topic['title']}\n"
        f"विषय क्षेत्र: {topic['focus']}\n"
        f"स्थानीय उदाहरण संकेत: {topic['example_hint']}\n"
        f"मुख्य शब्द संकेत: {keywords_str}\n"
        f"प्रस्तुति ढाँचा: {slot_cfg['format']}\n"
        f"लक्षित शब्द संख्या: {slot_cfg['min_words']} देखि {slot_cfg['max_words']} शब्द।\n"
        f"{quiz_instruction}"
        f"{source_block}\n"
        "पहिले प्रकाशित भइसकेका शीर्षकहरू (यी विषय र शीर्षक कदापि नदोहोर्‍याउनुहोस्):\n"
        f"{avoid_block}\n\n"
        "केवल शुद्ध JSON मात्र फर्काउनुहोस्:\n"
        "{\n"
        '  "headline": "आकर्षक र शुद्ध नेपाली शीर्षक",\n'
        '  "caption": "पूरा शुद्ध नेपाली Facebook पोस्ट र अन्त्यमा ३–४ सान्दर्भिक ह्यासट्याग",\n'
        '  "first_comment": "Quiz भए मात्र सही उत्तर र व्याख्या, नत्र खाली स्ट्रिङ"\n'
        "}"
    )

    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            temperature=0.32,
        ),
    )
    return sanitize_post_fields(parse_json_payload(response.text))


def proofread_nepali_post(
    client: genai.Client,
    post_data: dict[str, Any],
) -> dict[str, Any]:
    payload = json.dumps(post_data, ensure_ascii=False)
    prompt = (
        "तलको JSON मा रहेका 'headline', 'caption' र 'first_comment' लाई वरिष्ठ नेपाली भाषा सम्पादक बनेर कडा परिमार्जन गर्नुहोस्:\n"
        "१. ह्रस्व-दीर्घ, शिरविन्दु/चन्द्रविन्दु, विभक्ति र क्रियापदको लिङ्ग-वचन-पुरुष संगति शुद्ध पार्नुहोस्।\n"
        "२. नेपाली शब्दभित्र मिसिएको कुनै पनि विदेशी वा अनौठो अक्षर पूर्ण रूपमा हटाई शुद्ध देवनागरी शब्द लेख्नुहोस्।\n"
        "३. अंग्रेजी वा हिन्दी अनुवादजस्तो लाग्ने वाक्यलाई स्वाभाविक, सरल र प्रभावकारी नेपालीमा बदल्नुहोस्।\n"
        "४. तथ्य, स्रोत लिंक, ह्यासट्याग र Quiz का विकल्प (A, B, C, D) नबिगार्नुहोस्।\n"
        "५. उही key नामहरू कायम राखी शुद्ध JSON मात्र फर्काउनुहोस्:\n\n"
        f"{payload}"
    )
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            temperature=0.15,
        ),
    )
    return sanitize_post_fields(parse_json_payload(response.text))


def verify_facts_and_quiz_answer(
    client: genai.Client,
    post_data: dict[str, Any],
    mode: str,
    news_item: dict[str, str] | None = None,
) -> dict[str, Any]:
    source_text = (
        json.dumps(news_item, ensure_ascii=False)
        if news_item
        else "सामान्य प्रमाणित शैक्षिक ज्ञान"
    )
    post_text = json.dumps(post_data, ensure_ascii=False)
    prompt = (
        "तपाईं स्वतन्त्र तथ्य-जाँचकर्ता (Fact & Answer Verifier) हुनुहुन्छ।\n"
        f"पोस्टको प्रकार: {mode}\n"
        f"उपलब्ध स्रोत: {source_text}\n"
        f"जाँच्नुपर्ने पोस्ट JSON:\n{post_text}\n\n"
        "कडाइका साथ जाँच्नुहोस्:\n"
        "१. के पोस्टमा स्रोतबाहिरको कुनै अनुमानित मिति, ऐनको दफा, प्रतिशत वा सरकारी निर्णय दाबी गरिएको छ?\n"
        "२. यदि Quiz हो भने, के प्रश्न स्पष्ट छ, चार विकल्प (A, B, C, D) मध्ये ठ्याक्कै एउटा मात्र १००% सही उत्तर छ, र 'first_comment' को उत्तर तथा व्याख्या पूर्ण रूपमा सही छ?\n"
        "३. यदि सानो सुधारले उत्तर वा तथ्य पूर्ण सही हुन्छ भने 'corrected_post' मा सुधारिएको JSON दिनुहोस्; यदि आधारभूत रूपमै असत्य वा विवादित छ भने 'verified': false दिनुहोस्।\n\n"
        "केवल शुद्ध JSON मात्र फर्काउनुहोस्:\n"
        "{\n"
        '  "verified": true,\n'
        '  "confidence": 98,\n'
        '  "reason": "प्रमाणीकरणको छोटो नेपाली निष्कर्ष",\n'
        '  "corrected_post": {\n'
        '    "headline": "...",\n'
        '    "caption": "...",\n'
        '    "first_comment": "..."\n'
        "  }\n"
        "}"
    )
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            temperature=0.05,
        ),
    )
    verdict = json.loads(strip_markdown_fence(response.text))
    if not isinstance(verdict, dict):
        return {
            "verified": False,
            "confidence": 0,
            "reason": "अमान्य प्रमाणीकरण प्रतिक्रिया",
        }
    return verdict


# ==============================================================================
# ११. आधिकारिक Meta Graph API मार्फत Facebook Page मा प्रकाशन
# ==============================================================================


def publish_to_facebook_page(message: str, first_comment: str = "") -> str:
    if not FB_PAGE_ID or not FB_PAGE_TOKEN:
        raise RuntimeError("FB_PAGE_ID वा FB_PAGE_TOKEN सेट गरिएको छैन।")

    endpoint = f"{GRAPH_BASE}/{FB_PAGE_ID}/feed"
    last_err = ""
    for attempt in range(1, 4):
        res = requests.post(
            endpoint,
            data={"message": message, "access_token": FB_PAGE_TOKEN},
            timeout=30,
        )
        data = res.json()
        if res.ok and "id" in data:
            post_id = str(data["id"])
            if first_comment.strip():
                requests.post(
                    f"{GRAPH_BASE}/{post_id}/comments",
                    data={
                        "message": first_comment.strip(),
                        "access_token": FB_PAGE_TOKEN,
                    },
                    timeout=20,
                )
            return post_id

        err = data.get("error", data)
        last_err = json.dumps(err, ensure_ascii=False)
        code = err.get("code") if isinstance(err, dict) else None
        if code in (190, 200, 104):
            break
        time.sleep(attempt * 2)

    raise RuntimeError(f"Facebook API प्रकाशन असफल: {last_err}")


# ==============================================================================
# १२. समय तालिका मिलान, स्थिति अद्यावधिक र मुख्य सञ्चालन
# ==============================================================================


def resolve_slot(now_dt: datetime) -> str:
    if SLOT in DAILY_SLOTS:
        return SLOT
    hhmm = now_dt.strftime("%H:%M")
    if hhmm in DAILY_SLOTS:
        return hhmm
    return min(
        DAILY_SLOTS.keys(),
        key=lambda s: abs(
            (int(s[:2]) * 60 + int(s[3:])) - (now_dt.hour * 60 + now_dt.minute)
        ),
    )


def sync_state_summary(conn: sqlite3.Connection, today_str: str) -> None:
    row = conn.execute(
        "SELECT COUNT(*) FROM posts WHERE schedule_date = ? AND status = 'published'",
        (today_str,),
    ).fetchone()
    published_today = int(row[0]) if row else 0
    topic_cursor = int(get_meta(conn, "topic_cursor", "0"))
    STATE_FILE.write_text(
        json.dumps(
            {
                "daily_date": today_str,
                "published_today": published_today,
                "daily_target": DAILY_POST_TARGET,
                "total_topics": len(THIRTY_EDUCATION_TOPICS),
                "next_topic_index": topic_cursor,
                "updated_at": int(time.time()),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def build_verified_unique_post(
    conn: sqlite3.Connection,
    client: genai.Client,
    slot_cfg: dict[str, Any],
    topic: dict[str, Any],
    recent_rows: list[tuple[Any, ...]],
    news_item: dict[str, str] | None,
) -> tuple[dict[str, Any], str]:
    recent_headlines = [str(row[0]) for row in recent_rows]

    for attempt in range(1, MAX_GENERATION_ATTEMPTS + 1):
        candidate = generate_nepali_post(
            client=client,
            slot_cfg=slot_cfg,
            topic=topic,
            recent_headlines=recent_headlines,
            news_item=news_item,
        )
        candidate = proofread_nepali_post(client, candidate)

        verdict = verify_facts_and_quiz_answer(
            client=client,
            post_data=candidate,
            mode=str(slot_cfg["mode"]),
            news_item=news_item,
        )
        verified = bool(verdict.get("verified", False))
        confidence = int(verdict.get("confidence", 0) or 0)
        reason = str(verdict.get("reason", "")).strip()

        corrected = verdict.get("corrected_post")
        if isinstance(corrected, dict) and str(corrected.get("caption", "")).strip():
            candidate = sanitize_post_fields(corrected)

        glitches = find_script_glitches(candidate)
        is_dup, dup_reason = is_duplicate_content(
            str(candidate.get("headline", "")),
            str(candidate.get("caption", "")),
            recent_rows,
        )
        quiz_missing_answer = (
            slot_cfg["mode"] == "quiz"
            and not str(candidate.get("first_comment", "")).strip()
        )

        if (
            verified
            and confidence >= 92
            and not glitches
            and not is_dup
            and not quiz_missing_answer
        ):
            return candidate, f"verified={verified},confidence={confidence},{reason}"

        log_error(
            conn,
            f"quality_gate_attempt_{attempt}",
            (
                f"verified={verified} confidence={confidence} glitches={glitches[:8]} "
                f"dup={is_dup}({dup_reason}) quiz_missing={quiz_missing_answer} reason={reason}"
            ),
        )
        recent_headlines.insert(0, str(candidate.get("headline", "")))

    raise RuntimeError(
        "शुद्ध नेपाली, नदोहोरिएको र पूर्ण प्रमाणित पोस्ट अधिकतम प्रयासमा तयार हुन सकेन।"
    )


def run_self_check() -> None:
    assert len(THIRTY_EDUCATION_TOPICS) == 30, "३० वटा शीर्षक अनिवार्य छन्।"
    assert len(DAILY_SLOTS) == DAILY_POST_TARGET, "दैनिक ७ वटा स्लट अनिवार्य छन्।"
    sample_ok = {
        "headline": "कक्षाकोठामा सक्रिय सिकाइको महत्त्व",
        "caption": "विद्यार्थीले आफैं गरेर सिक्दा ज्ञान दिगो हुन्छ। #EducationNepal",
        "first_comment": "",
    }
    assert find_script_glitches(sample_ok) == [], "शुद्ध नेपालीमा त्रुटि देखियो।"
    sample_bad = {
        "headline": "नाoपजातीय सीपसमेਤ",
        "caption": "परीक्षण",
        "first_comment": "",
    }
    assert len(find_script_glitches(sample_bad)) >= 2, "अशुद्ध लिपि पक्रिन सकेन।"
    print(
        f"SELF_CHECK_OK topics={len(THIRTY_EDUCATION_TOPICS)} "
        f"slots={len(DAILY_SLOTS)} rules={len(DETAILED_NEPALI_WRITING_RULES)}"
    )


def main() -> None:
    if "--self-check" in sys.argv:
        run_self_check()
        return

    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY सेट गरिएको छैन।")

    conn = init_db()
    now_dt = datetime.now(NEPAL_TZ)
    today_str = now_dt.strftime("%Y-%m-%d")
    slot_time = resolve_slot(now_dt)

    existing = conn.execute(
        "SELECT status, fb_post_id FROM posts WHERE schedule_date = ? AND slot_time = ?",
        (today_str, slot_time),
    ).fetchone()
    if existing and str(existing[0]) == "published":
        print(f"Slot {slot_time} ({today_str}) पहिले नै प्रकाशित भइसकेको छ: {existing[1]}")
        sync_state_summary(conn, today_str)
        return

    slot_cfg = dict(DAILY_SLOTS[slot_time])
    topic = select_next_topic(conn, slot_time, today_str)
    news_item: dict[str, str] | None = None

    if slot_cfg["mode"] == "news":
        news_item = fetch_verified_news(conn)
        if not news_item:
            slot_cfg["mode"] = "evergreen"
            slot_cfg["format"] = "प्रमाणित शैक्षिक नीति र सुधार विश्लेषण"

    recent_rows = conn.execute(
        "SELECT headline, caption FROM posts ORDER BY id DESC LIMIT 45"
    ).fetchall()

    client = genai.Client(api_key=GEMINI_API_KEY)
    verified_post, verification_note = build_verified_unique_post(
        conn=conn,
        client=client,
        slot_cfg=slot_cfg,
        topic=topic,
        recent_rows=recent_rows,
        news_item=news_item,
    )

    headline = str(verified_post["headline"]).strip()
    caption = str(verified_post["caption"]).strip()
    first_comment = str(verified_post.get("first_comment", "")).strip()
    source_url = news_item["link"] if news_item else ""
    dedup_hash = normalize_hash(headline, caption)

    dup_hash_row = conn.execute(
        "SELECT id FROM posts WHERE dedup_hash = ?",
        (dedup_hash,),
    ).fetchone()
    if dup_hash_row:
        raise RuntimeError("उही विषयवस्तुको dedup_hash पहिले नै डाटाबेसमा सुरक्षित छ।")

    try:
        fb_post_id = publish_to_facebook_page(caption, first_comment)
        now_ts = int(time.time())
        conn.execute(
            """
            INSERT INTO posts (
                schedule_date, slot_time, topic_id, category, headline, caption,
                first_comment, source_url, dedup_hash, fb_post_id,
                verification_note, status, attempts, last_error, created_at, published_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'published', 1, '', ?, ?)
            ON CONFLICT(schedule_date, slot_time) DO UPDATE SET
                topic_id = excluded.topic_id,
                category = excluded.category,
                headline = excluded.headline,
                caption = excluded.caption,
                first_comment = excluded.first_comment,
                source_url = excluded.source_url,
                dedup_hash = excluded.dedup_hash,
                fb_post_id = excluded.fb_post_id,
                verification_note = excluded.verification_note,
                status = 'published',
                attempts = posts.attempts + 1,
                last_error = '',
                published_at = excluded.published_at
            """,
            (
                today_str,
                slot_time,
                int(topic["id"]),
                str(topic["title"]),
                headline,
                caption,
                first_comment,
                source_url,
                dedup_hash,
                fb_post_id,
                verification_note,
                now_ts,
                now_ts,
            ),
        )
        conn.commit()
        sync_state_summary(conn, today_str)
        print(
            f"PUBLISHED {today_str} {slot_time} "
            f"[topic={topic['id']}: {topic['title']}] -> {fb_post_id}"
        )
    except Exception as exc:
        log_error(conn, f"publish_{slot_time}", str(exc))
        raise


if __name__ == "__main__":
    main()
