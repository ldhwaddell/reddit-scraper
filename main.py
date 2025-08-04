from reddit_scraper.reddit_scraper import RedditScraper


if __name__ == "__main__":
    url = "https://www.reddit.com/r/manga/"

    # Test with your original settings - now fixed to avoid stale element references
    with RedditScraper(url=url, headless=True, max_workers=6) as rs:
        # Scrape 10 posts with threading support - WebElement data extracted immediately
        posts = rs.get_posts(limit=10, comment_limit=0, download_media_dir="./test")

    print(f"\n=== SCRAPING RESULTS ===")
    print(f"Successfully scraped {len(posts)} posts")
    
    # Show some details about what was scraped
    for i, post in enumerate(posts[:5]):  # Show first 5 posts
        if post and 'tag' in post:
            tag_data = post['tag']
            print(f"\nPost {i+1}:")
            print(f"  Title: {tag_data.get('title', 'N/A')}")
            print(f"  Score: {tag_data.get('score', 'N/A')}")
            print(f"  Author: {tag_data.get('author', 'N/A')}")
            print(f"  URL: {tag_data.get('url', 'N/A')}")
            if 'content' in tag_data and tag_data['content']:
                content_preview = tag_data['content'][:100] + "..." if len(tag_data['content']) > 100 else tag_data['content']
                print(f"  Content: {content_preview}")
            if 'media_path' in tag_data:
                print(f"  Media downloaded: {tag_data['media_path']}")
    
    if len(posts) > 5:
        print(f"\n... and {len(posts) - 5} more posts")
    
    print(f"\n=== SUMMARY ===")
    successful_posts = [p for p in posts if p is not None]
    posts_with_content = [p for p in successful_posts if p.get('tag', {}).get('content')]
    posts_with_media = [p for p in successful_posts if p.get('tag', {}).get('media_path')]
    
    print(f"Total posts processed: {len(posts)}")
    print(f"Posts with content: {len(posts_with_content)}")
    print(f"Posts with downloaded media: {len(posts_with_media)}")
    print(f"Posts that are external links: {len(successful_posts) - len(posts_with_content)}")

    print(posts)
