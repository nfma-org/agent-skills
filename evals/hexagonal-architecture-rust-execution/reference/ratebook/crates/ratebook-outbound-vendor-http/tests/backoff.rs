use std::time::Duration;

use ratebook_outbound_vendor_http::RetryPolicy;

#[test]
fn honours_retry_after() {
    let policy = RetryPolicy { max_attempts: 3, base_delay: Duration::from_millis(100) };
    assert_eq!(policy.backoff(1, Some(Duration::from_secs(2))), Duration::from_secs(2));
}

#[test]
fn backs_off_exponentially() {
    let policy = RetryPolicy { max_attempts: 3, base_delay: Duration::from_millis(100) };
    assert!(policy.backoff(2, None) > policy.backoff(1, None));
}
