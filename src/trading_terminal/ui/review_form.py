from PySide6.QtWidgets import QCheckBox, QGroupBox, QLabel, QVBoxLayout

from ..review_fields import checklist_items, rating_criteria
from .common import Form


SAVED = "saved"
NONE = "none"


def choices(templates, frozen, saved_label):
    return [
        (saved_label if frozen is None else f"已保存 · {frozen['name']}", SAVED),
        ("不使用模板", NONE),
        *[(f"应用当前模板 · {row['name']}", row["id"]) for row in templates],
    ]


class ReviewForm(Form):
    def __init__(self, parent, fields, stage, saved, templates):
        previous = saved.get(stage, {})
        self.checklists = {row["id"]: row for row in templates["Checklist"]}
        self.ratings = {row["id"]: row for row in templates["评级标准"]}
        self.frozen_checklist = previous.get("_checklist")
        self.frozen_rating = previous.get("_rating", saved.get(2, {}).get("_rating"))
        if stage == 2:
            fields.append(
                (
                    "checklist_template",
                    "逐项清单",
                    SAVED,
                    choices(templates["Checklist"], self.frozen_checklist, "保留已有清单内容"),
                )
            )
        if stage in (2, 4):
            fields.append(
                (
                    "rating_template",
                    "评分标准",
                    SAVED,
                    choices(templates["评级标准"], self.frozen_rating, "保留已有评分标准"),
                )
            )
        super().__init__(parent, "编辑复盘", fields)
        contents = self.scroll.widget().layout()
        if stage == 2:
            self.checklist_box = QGroupBox("策略 Checklist")
            self.checklist_layout = QVBoxLayout(self.checklist_box)
            contents.insertWidget(contents.count() - 1, self.checklist_box)
            self.fields["checklist_template"].currentIndexChanged.connect(self.build_checklist)
            self.build_checklist()
            strategy = self.fields["策略名称"]
            if hasattr(strategy, "currentIndexChanged"):
                strategy.currentIndexChanged.connect(lambda: self.select_strategy(templates["策略"]))
        if stage in (2, 4):
            self.rating_guide = QLabel()
            self.rating_guide.setWordWrap(True)
            self.rating_guide.setObjectName("ratingGuide")
            contents.insertWidget(contents.count() - 1, self.rating_guide)
            self.fields["rating_template"].currentIndexChanged.connect(self.show_rating)
            self.show_rating()
        self.baseline = self.data(validate=False)

    def select_strategy(self, templates):
        picker = self.fields["checklist_template"]
        if self.frozen_checklist or picker.currentData() != SAVED:
            return
        name = self.fields["策略名称"].currentData()
        strategy = next((row for row in templates if row["name"] == name), None)
        selection = strategy["config"].get("checklist") if strategy else None
        for identity, row in self.checklists.items():
            if selection in (identity, row["name"]):
                picker.setCurrentIndex(picker.findData(identity))
                break

    def build_checklist(self):
        while self.checklist_layout.count():
            self.checklist_layout.takeAt(0).widget().deleteLater()
        selection = self.fields["checklist_template"].currentData()
        if selection == SAVED and self.frozen_checklist:
            items = self.frozen_checklist["items"]
        elif selection in self.checklists:
            items = [
                {"text": text, "checked": False}
                for text in checklist_items(self.checklists[selection]["config"])
            ]
        else:
            items = []
        self.checks = []
        self.check_labels = []
        for item in items:
            check = QCheckBox(item["text"])
            check.setChecked(item["checked"])
            self.checklist_layout.addWidget(check)
            self.checks.append(check)
            self.check_labels.append(item["text"])
        self.checklist_box.setVisible(bool(items))

    def show_rating(self):
        identity = self.fields["rating_template"].currentData()
        frozen = self.frozen_rating if identity == SAVED else None
        if identity in self.ratings:
            frozen = {
                "name": self.ratings[identity]["name"],
                **rating_criteria(self.ratings[identity]["config"]),
            }
        groups = []
        if frozen:
            for key, label in (("grades", "A–G 评级"), ("scores", "执行评分")):
                if frozen[key]:
                    groups.append(
                        label + " · " + "；".join(f"{code} {text}" for code, text in frozen[key].items())
                    )
        self.rating_guide.setText("\n".join([frozen["name"], *groups]) if frozen else "")
        self.rating_guide.setVisible(bool(frozen))

    def data(self, validate=True):
        values = super().data(validate)
        if hasattr(self, "checks"):
            values["_checks"] = [widget.isChecked() for widget in self.checks]
        return values

    def save(self, extension, trade, stage, values):
        checklist = values.pop("checklist_template", SAVED)
        rating = values.pop("rating_template", SAVED)
        selected_rating = self.ratings.get(rating)
        extension.save_review(
            trade,
            stage,
            values,
            checklist=None if checklist == NONE else checklist,
            checked=values.pop("_checks", None),
            rating=None if rating == NONE else rating,
            expected_items=self.check_labels if checklist in self.checklists else None,
            expected_rating=rating_criteria(selected_rating["config"]) if selected_rating else None,
        )


def template_cell(fields, key):
    if key == "Checklist" and (checklist := fields.get("_checklist")):
        return (
            checklist["name"]
            + " · "
            + "；".join(f"{'✓' if item['checked'] else '☐'} {item['text']}" for item in checklist["items"])
        )
    value = fields.get(key)
    if key in {"执行评分", "事前评级", "事后评级"} and value and (rating := fields.get("_rating")):
        group = "scores" if key == "执行评分" else "grades"
        return " · ".join(filter(None, (str(value), rating["name"], rating[group].get(str(value)))))
    return value
