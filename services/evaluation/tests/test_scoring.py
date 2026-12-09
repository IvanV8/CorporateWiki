from app.domain.scoring import calculate_metrics, evaluate_case


def test_identical_models_agree_on_mock_answers():
    cases = [
        evaluate_case(f"Как подать заявку {index}?", "Заполните форму.", None, None, "model", "model")
        for index in range(20)
    ]
    assert {case.verdict for case in cases} == {"ok", "missing_source"}
    for case in cases:
        assert case.candidate_ok == case.baseline_ok
        assert case.candidate_answer == case.baseline_answer
        assert (case.candidate_answer == "Заполните форму.") is case.candidate_ok


def test_metrics_handle_no_completed_cases_and_no_source_documents():
    assert calculate_metrics(0, 0, 0, 0, 0, 0) == {}
    assert calculate_metrics(3, 1, 2, 0, 0, 0) == {
        "accuracy": 0.6667,
        "baseline_accuracy": 0.3333,
        "groundedness": 0.0,
        "baseline_groundedness": 0.0,
        "citation_quality": 0.0,
    }
