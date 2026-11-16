from scripts.gov12345_scale_data import build_dataset, digest


def test_scale_dataset_is_frozen_disjoint_and_explicitly_synthetic():
    dataset = build_dataset()
    assert dataset == build_dataset()
    assert len(dataset["policies"]) >= 100
    assert len(dataset["questions"]) == 1200
    assert dataset["production_import_allowed"] is False
    assert all(item["synthetic"] for item in dataset["policies"])
    dev = {case["family"] for case in dataset["questions"] if case["split"] == "dev"}
    test = {case["family"] for case in dataset["questions"] if case["split"] == "test"}
    assert dev.isdisjoint(test)
    assert len({case["id"] for case in dataset["questions"]}) == 1200
    assert len({case["text"] for case in dataset["questions"]}) == 1200
    assert len({clause["text"] for clause in dataset["clauses"]}) == len(dataset["clauses"])
    assert digest(dataset) == digest(build_dataset())


def test_historical_embedding_does_not_inherit_current_document_number():
    from scripts.evaluate_gov12345_scale import clause_text

    data = build_dataset()
    policies = {row["_id"]: row for row in data["policies"]}
    versions = {row["_id"]: row for row in data["versions"]}
    clause = next(row for row in data["clauses"] if row["policy_version_id"].endswith("v1"))
    text = clause_text(clause, policies, versions)
    policy = policies[versions[clause["policy_version_id"]]["policy_id"]]
    assert policy["document_number"] not in text
    assert "2024" in text
