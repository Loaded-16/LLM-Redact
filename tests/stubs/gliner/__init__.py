"""Stand-in for the gliner package, used only by tests (the real model is a
600 MB download). Mimics the API Presidio's GLiNERRecognizer calls."""


class GLiNERConfig:  # noqa: D101
    pass


class _Tokenizer:
    def __call__(self, text, **kw):
        return {"input_ids": list(range(len(text.split())))}

    def tokenize(self, text):
        return text.split()

    def encode(self, text, **kw):
        return list(range(len(text.split())))


class _Processor:
    transformer_tokenizer = _Tokenizer()


class GLiNER:
    """Finds the made-up name 'Xavier Qubain' only, labelled 'person'."""

    loads = 0
    data_processor = _Processor()

    @classmethod
    def from_pretrained(cls, name, **kw):
        cls.loads += 1
        return cls()

    def predict_entities(self, text, labels, flat_ner=False, threshold=0.3, multi_label=False):
        out = []
        name = "Xavier Qubain"
        start = text.find(name)
        while start >= 0:
            out.append({"start": start, "end": start + len(name), "label": "person", "score": 0.95, "text": name})
            start = text.find(name, start + 1)
        # The real model also reports the halves of a full name.
        if "first name" in labels and "Sara Khoury" in text:
            start = text.find("Sara Khoury")
            out.append({"start": start, "end": start + 4, "label": "first name", "score": 0.9, "text": "Sara"})
            out.append({"start": start + 5, "end": start + 11, "label": "last name", "score": 0.9, "text": "Khoury"})
        # Like the real model, guess at any label it is given.
        if "CREDIT_CARD" in labels and "70 123 456\n81 126 541" in text:
            start = text.find("70 123 456\n81 126 541")
            out.append({"start": start, "end": start + 21, "label": "CREDIT_CARD", "score": 0.8, "text": ""})
        # The real model also takes a bare balance for an ID number.
        if "passport number" in labels and "151 249 997" in text:
            start = text.find("151 249 997")
            out.append({"start": start, "end": start + 11, "label": "passport number", "score": 0.48, "text": ""})
            out.append({"start": start, "end": start + 11, "label": "bank account number", "score": 0.44, "text": ""})
        # And the heading "iban" for an IBAN.
        if "iban" in labels and "name,iban" in text:
            start = text.find("name,iban") + 5
            out.append({"start": start, "end": start + 4, "label": "iban", "score": 0.8, "text": "iban"})
        return out
