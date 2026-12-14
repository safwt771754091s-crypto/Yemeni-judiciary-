# الخادم المحلي للذكاء الاصطناعي القضائي

تضيف هذه المرحلة خدمة OCR عربية محلية، ونموذج لغة محلياً، وقاعدة PostgreSQL/pgvector محلية بجانب منصة القاضي اليمني. لا تستخدم مفاتيح Gemini أو OpenAI أو خدمات OCR خارجية أثناء معالجة القضايا.

## المكونات

- PDF الرقمي: تستخرج المنصة طبقة النص عبر PyMuPDF.
- PDF المصوّر والصور: تُرسل صورة الصفحة إلى خدمة Nuqta OCR الخاصة داخل شبكة Docker. Nuqta-Arabic-OCR 0.8B بصيغة GGUF الكمية Q4_K_M هو المحرك الأساسي عبر Ollama المحلي، وTesseract العربي/الإنجليزي احتياطي عند تعذر النموذج أو فشله.
- التحليل وصياغة المسودة: يتصل مزوّد OpenAI-compatible بخادم Ollama المحلي، مع Qwen3 4B افتراضياً.
- القوانين والبيانات: يستخدم وضع الاستضافة الذاتية خدمة PostgreSQL/pgvector الموجودة في docker-compose.yml، ويخزن البيانات محلياً في volume دائم.
- النطق: Piper TTS مشروع مستقل؛ لا يدخل في مسار استخراج النص أو صياغة الحكم حتى يتم التحقق من ترخيص الصوت العربي المختار وجودته.

## التشغيل

المتطلبات: Docker Engine وDocker Compose، وذاكرة RAM ومساحة تخزين كافيتان. يفضّل GPU متوافق لتسريع OCR والنموذج اللغوي؛ يمكن أن يعمل CPU لكن المعالجة قد تكون بطيئة.

1. أنشئ ملف .env بالطريقة المعتادة للمنصة، واضبط APP_ENV=production وCANONICAL_HOST فارغاً لهذا النمط المستضاف ذاتياً، وJWT_SECRET وOWNER_PASSWORD فريدين. اضبط POSTGRES_PASSWORD وOCR_SERVICE_TOKEN بقيمتين عشوائيتين؛ لتوليد كلمة مرور قاعدة آمنة داخل رابط الاتصال استخدم openssl rand -hex 32. لا تضع القيم السرية في GitHub أو في ملفات عامة.
2. شغّل المنصة مع طبقة الخدمات المحلية:

   docker compose -f docker-compose.yml -f docker-compose.local-ai.yml up -d --build

3. نزّل نموذج اللغة مرة واحدة إلى مخزن Ollama الدائم:

   docker compose -f docker-compose.yml -f docker-compose.local-ai.yml exec ollama ollama pull qwen3:4b

4. نزّل نموذج Nuqta العربي المحلي مرة واحدة إلى مخزن Ollama الدائم:

   docker compose -f docker-compose.yml -f docker-compose.local-ai.yml exec ollama ollama pull hf.co/SalahALHaismawi/Nuqta-Arabic-OCR-0.8B-GGUF:Q4_K_M

5. أدخل المدونة القانونية اليمنية المرفقة إلى قاعدة البيانات المحلية بعد جاهزية API:

   docker compose -f docker-compose.yml -f docker-compose.local-ai.yml exec api python scripts/seed_corpus.py --file app/data/corpus/yemeni_laws.json

   المدونة المرفقة تضم 8 قوانين ونحو 4300 مادة وفق README الحالي؛ يجب مراجعة تاريخ كل تشريع وتعديلاته ومصدره قبل الاعتماد القضائي.

6. يحتاج التشغيل الأول إلى الإنترنت لتنزيل صور الحاويات ونموذجي Qwen3 وNuqta. تُحفظ الأوزان في volume Ollama الدائم؛ بعد اكتمال التنزيل والتأكد من نجاح المعالجة يمكن فصل الإنترنت.
6. للوصول من خارج شبكة الخادم عبر HTTPS دون فتح منفذ API للعامة: أنشئ Cloudflare Tunnel في حسابك، واضبط Public Hostname ليحوّل إلى http://api:8000، وضع رمز النفق في CLOUDFLARE_TUNNEL_TOKEN داخل .env، ثم شغّل مع --profile public-access:

   docker compose -f docker-compose.yml -f docker-compose.local-ai.yml --profile public-access up -d

   اضبط APP_BASE_URL على رابط HTTPS العام. بديل ذلك شبكة VPN مثل WireGuard. لا تفتح منافذ PostgreSQL أو Ollama أو OCR للإنترنت.
7. افحص جاهزية OCR:

   docker compose -f docker-compose.yml -f docker-compose.local-ai.yml exec api python -c "import urllib.request; print(urllib.request.urlopen('http://nuqta-ocr:8080/health').read().decode())"

## الحدود ومتطلبات الإنتاج

1. هذا خادم مركزي خاص، وليس نموذجاً موزعاً داخل كل هاتف. يمكن الوصول إليه من أي محافظة أو دولة عبر عنوان HTTPS آمن وشبكة خاصة/VPN أو بوابة موثوقة. لا تفتح منفذ Ollama أو OCR أو PostgreSQL للعامة.
2. Vercel Serverless لا يشغّل نموذج Ollama دائماً أو GPU. يجب أن يعمل هذا المكدس على جهاز خادم تملكه أو خادم خاص دائم التشغيل. يمكن إبقاء الواجهة على Vercel وتوجيه API إلى الخادم الخاص بعد ضبط المصادقة وCORS والبوابة الآمنة.
3. التشغيل الأول يتطلب تنزيل صور الحاويات وأوزان النماذج. «دون إنترنت» يعني بعد التهيئة والتخزين المحلي، وليس قبل تنزيل أي شيء.
4. إعداد المتجهات الحالي يبقى hash لتفادي تغيير أبعاد pgvector أو إعادة فهرسة قاعدة التشريعات دون ترحيل واختبار. البحث النصي العربي الهجين يستمر، لكن البحث الدلالي بنموذج embeddings محلي يحتاج مرحلة مستقلة.
5. arabic-documents-ocr مشروع تدريب/تهيئة Gemma وليس نموذج تشغيل قانوني جاهزاً. وPDF2Text-Arabic يتطلب Python 3.13، لذلك لا يُثبت داخل بيئة المنصة Python 3.12 حالياً.
6. المستودع يحتوي حالياً مدونة يمنية، وليس قوانين جميع دول العالم. التوسع الدولي يتطلب إضافة نصوص رسمية لكل دولة، وتحديد تاريخ النفاذ والتعديلات والإلغاء واللغة والاختصاص القضائي، مع مصدر موثق لكل مادة.
7. يجب اختبار Nuqta وTesseract على ملفات قضايا يمنية متنوعة، وقياس CER/WER واسترجاع الأرقام والتواريخ وأسماء الأطراف قبل تفعيل المسار لجميع المستخدمين.

## حالة هذه الإضافة

هذه الملفات تضيف خدمة OCR محلية وطبقة Compose لإعداد Ollama وقاعدة بيانات محلية. لا تعني إضافتها إلى GitHub أن الخادم نُشر أو أن أوزان النماذج نُزّلت أو أن التكامل اجتاز اختبارات الإنتاج. يجب إكمال البناء والتحقق على جهاز الخادم الفعلي قبل تحويل حركة القضايا إليه.
