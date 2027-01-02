//! Integration tests for request admission.

#[test]
fn admits_requests_within_the_limit() {
    assert_eq!(toolcore::admit(3), Ok(3), "three questions fit");
}

#[test]
fn rejects_requests_over_the_limit() {
    assert!(toolcore::admit(65).is_err(), "sixty-five questions exceed the limit");
}
