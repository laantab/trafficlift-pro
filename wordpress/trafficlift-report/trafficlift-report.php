<?php
/**
 * Plugin Name: TrafficLift Website Report
 * Description: Shares recent daily Koko Analytics totals with TrafficLift and lets TrafficLift publish blog posts the owner approved.
 * Version: 1.1.0
 */
defined('ABSPATH') || exit;
function trafficlift_key_ok($request) {
    return hash_equals('f4b11d7073b4270927748c952c7d7134666ae89d6d700efe00b7dcdab1a961c4', hash('sha256', (string) $request->get_header('X-TrafficLift-Key')));
}
add_action('rest_api_init', function () {
    register_rest_route('trafficlift/v1', '/totals', [
        'methods' => 'GET',
        'permission_callback' => 'trafficlift_key_ok',
        'callback' => function () {
            if (!defined('KOKO_ANALYTICS_VERSION')) {
                return new WP_Error('inactive', 'Koko Analytics unavailable.', ['status' => 503]);
            }
            global $wpdb;
            $today = current_datetime();
            $start = $today->modify('-6 days')->format('Y-m-d');
            $rows = $wpdb->get_results($wpdb->prepare(
                "SELECT date, visitors, pageviews FROM {$wpdb->prefix}koko_analytics_site_stats WHERE date BETWEEN %s AND %s ORDER BY date",
                $start, $today->format('Y-m-d')
            ), ARRAY_A);
            if ($wpdb->last_error) {
                return new WP_Error('unavailable', 'Totals unavailable.', ['status' => 503]);
            }
            $response = rest_ensure_response(['days' => $rows]);
            $response->header('Cache-Control', 'private, no-store');
            return $response;
        }
    ]);
    // One new blog post per call. It can add a post; it cannot change or delete anything.
    register_rest_route('trafficlift/v1', '/posts', [
        'methods' => 'POST',
        'permission_callback' => 'trafficlift_key_ok',
        'callback' => function ($request) {
            $title = sanitize_text_field((string) $request->get_param('title'));
            $slug = sanitize_title((string) $request->get_param('slug'));
            $description = sanitize_text_field((string) $request->get_param('description'));
            $content = wp_kses_post((string) $request->get_param('content'));
            if ($title === '' || $slug === '' || $description === '' || strlen($content) < 600) {
                return new WP_Error('incomplete', 'Post incomplete.', ['status' => 400]);
            }
            if (get_page_by_path($slug, OBJECT, ['post', 'page'])) {
                return new WP_Error('exists', 'A post already uses that address.', ['status' => 409]);
            }
            $admins = get_users(['role' => 'administrator', 'number' => 1, 'orderby' => 'ID', 'fields' => 'ID']);
            $id = wp_insert_post(wp_slash([
                'post_type' => 'post', 'post_status' => 'publish', 'post_title' => $title, 'post_name' => $slug,
                'post_excerpt' => $description, 'post_content' => $content, 'post_author' => $admins ? (int) $admins[0] : 0,
            ]), true);
            if (is_wp_error($id)) {
                return new WP_Error('unsaved', 'Post not saved.', ['status' => 500]);
            }
            update_post_meta($id, 'slim_seo', wp_slash(['title' => $title . ' - ' . get_bloginfo('name'), 'description' => $description]));
            $image = (int) $request->get_param('image');
            if ($image && wp_attachment_is_image($image)) {
                set_post_thumbnail($id, $image);
            }
            $response = rest_ensure_response(['id' => $id, 'link' => get_permalink($id)]);
            $response->set_status(201);
            $response->header('Cache-Control', 'private, no-store');
            return $response;
        }
    ]);
});
