def echo_llm(payload, call):
    try: return {"reply": call("llm", prompt=payload["prompt"])["text"]}
    except Exception as e: return {"error": str(e)}
