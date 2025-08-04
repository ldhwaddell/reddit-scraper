import logging
import re
import traceback
import requests
import html
import time
import os
from concurrent import futures
from typing import Optional, Type, Dict, List
from types import TracebackType
from urllib.parse import urlparse, urljoin

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None
    logging.warning("BeautifulSoup not available. HTML parsing will be limited.")

from fake_useragent import UserAgent
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from selenium.common.exceptions import (
    WebDriverException,
    NoSuchElementException,
    TimeoutException,
)

from .comments import CommentScraper
from .media import MediaScraper
from .utils import scroll_page

# Set up logger
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)-8s %(levelname)-8s [%(funcName)s:%(lineno)d] %(message)s",
)
logger = logging.getLogger(__name__)


class RedditScraper:
    def __init__(self, url: str, headless: bool = False, max_workers: int = 8) -> None:
        """
        Initializes the RedditScraper with a specified URL, headless browsing option, and max worker threads.

        :param url: The URL to scrape, expected to be a Reddit URL.
        :param headless: Whether to run the browser in headless mode. Defaults to False.
        :param max_workers: The maximum number of worker threads for concurrent execution. Defaults to 8.
        """
        self.url = self.validate_reddit_url(url)
        self.headless = headless
        self.max_workers = max_workers

    def __enter__(self):
        """
        Context manager entry method to initialize the web driver and open the URL.

        :return: Returns an instance of RedditScraper.
        :raises WebDriverException: If there's a failure in initializing the Chrome WebDriver.
        :raises Exception: For any other errors during initialization.
        """
        try:
            self.driver = self.build_web_driver(headless=self.headless)
            self.driver.get(self.url)
            return self

        except WebDriverException as e:
            logging.error(f"Failed to initialize Chrome WebDriver: {e}")
            raise e
        except Exception as e:
            logging.error(f"Error occurred initializing RedditScraper: {e}")
            raise e

    def __exit__(
        self,
        exception_type: Optional[Type[BaseException]],
        exception_value: Optional[BaseException],
        exception_traceback: Optional[TracebackType],
    ) -> bool:
        """
        Context manager exit method to handle exceptions and ensure clean up.

        :param exception_type: The type of the exception if an exception has been raised.
        :param exception_value: The value of the exception if an exception has been raised.
        :param exception_traceback: The traceback of the exception if an exception has been raised.
        :return: False if an exception occurred, True otherwise.
        """
        if exception_type:
            error_message = (
                f"An error occurred: {exception_type.__name__}: {exception_value}"
            )
            logging.error(error_message)
            logging.error("Traceback details:")
            traceback_details = "".join(traceback.format_tb(exception_traceback))
            logging.error(traceback_details)
            return False

        self.quit_web_driver(driver=self.driver)

        # No exception, so clean exit
        return True

    def build_web_driver(self, headless: bool = True) -> webdriver.Chrome:
        """
        Builds and returns a Chrome WebDriver with specified options.

        :param headless: Specifies whether to run the web driver in headless mode. Defaults to True.
        :return: An instance of Chrome WebDriver with the specified options.
        """
        options = webdriver.ChromeOptions()

        # Add WSL-specific options
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        options.add_argument("--remote-debugging-port=9222")

        if headless:
            user_agent = UserAgent()
            options.add_argument(f"user-agent={user_agent.random}")
            options.add_argument("--headless")
            options.add_argument("--window-size=1920,1080")

        # Use system ChromeDriver since it's already installed
        return webdriver.Chrome(options=options)

    def quit_web_driver(self, driver: webdriver.Chrome) -> None:
        """
        Safely quits the WebDriver, handling any exceptions.

        :param driver: The instance of Chrome WebDriver to be quit.
        """
        try:
            driver.quit()
        except WebDriverException as e:
            logging.error(f"Failed to close WebDriver: {e}")

    def validate_reddit_url(self, url: str) -> str:
        """
        Validates if the provided URL is a valid Reddit URL.

        :param url: The URL to validate.
        :return: The original URL if valid.
        :raises Exception: If the URL is not a valid Reddit URL or has an illegal subreddit path.
        """
        parts = urlparse(url)

        if not re.search(r"www\.reddit\.com", parts.netloc):
            raise Exception("Invalid URL. Must be a link to reddit")

        if not re.fullmatch(
            r"/r/([A-Za-z0-9_]{3,21})(/(hot|new|top|rising))?/?", parts.path
        ):
            raise Exception("Invalid URL. Illegal subreddit path")

        return url

    def validate_limit(self, limit: Optional[int]) -> bool:
        """
        Validates the limit for the number of posts or comments to scrape.

        :param limit: The limit for the number of posts to scrape. Can be None for no limit.
        :return: True if the limit is valid, False otherwise.
        """
        if limit is None:
            return True

        # Check if limit is an integer
        if not isinstance(limit, int):
            logging.error("Limit must be an integer")
            return False

        # Check if limit is a positive integer
        if limit < 0:
            logging.error(f"Limit cannot be negative. {limit} provided")
            return False

        return True

    def scrape_post_tag(self, post: WebElement) -> Dict[str, str]:
        """
        Extracts specific attributes from a post web element.

        :param post: The web element representing a post.
        :return: A dictionary containing key-value pairs of various attributes of the post. Each key and value is a string.
        """
        attributes = [
            "permalink",
            "content-href",
            "comment-count",
            "feedindex",
            "is-not-brand-safe",
            "created-timestamp",
            "post-title",
            "post-type",
            "score",
            "author",
            "id",
        ]

        content = {attr: post.get_attribute(attr) for attr in attributes}

        return content

    def scrape_post_content(
        self, driver: webdriver.Chrome, post_id: str
    ) -> Optional[str]:
        """
        Scrapes the content of a post using corrected CSS selectors.
        This method serves as a fallback when the JSON API fails.

        :param driver: The Chrome WebDriver instance used to access and interact with the webpage.
        :param post_id: The ID of the post to scrape content from.
        :return: A string containing the formatted text content of the post, or None if the post element is not found.
        :raises NoSuchElementException: If the specified elements are not found in the webpage.
        """
        try:
            # Wait for the page to fully load
            WebDriverWait(driver, 15).until(
                EC.presence_of_element_located((By.TAG_NAME, "shreddit-post"))
            )
            
            time.sleep(3)  # Additional wait for dynamic content
            
            # Log current URL for debugging
            current_url = driver.current_url
            logging.info(f"Currently on URL: {current_url} for post {post_id}")
            
            # Corrected selectors based on current Reddit HTML structure
            selectors = [
                # Most specific - target the exact content structure
                'div[slot="text-body"] div[data-post-click-location="text-body"]',
                
                # Target the markdown content div
                'div[slot="text-body"] .md',
                
                # Target content by data attribute
                '[data-post-click-location="text-body"]',
                
                # Target the rtjson content div pattern
                f'div[id="{post_id}-post-rtjson-content"]',
                'div[id*="-post-rtjson-content"]',
                
                # Target paragraphs within text body
                'div[slot="text-body"] p',
                
                # Additional fallback selectors
                f'shreddit-post[id="{post_id}"] div[slot="text-body"]',
                'div[data-post-click-location="text-body"] p',
                'div.md p'
            ]
            
            # Try each selector
            for selector in selectors:
                try:
                    element = driver.find_element(By.CSS_SELECTOR, selector)
                    raw_text = element.get_attribute("innerText")
                    
                    if raw_text and raw_text.strip() and len(raw_text.strip()) > 50:
                        logging.info(f"Found content using selector: {selector} for post {post_id}")
                        logging.info(f"Content preview: {raw_text.strip()[:100]}...")
                        return raw_text.strip()
                        
                except NoSuchElementException:
                    continue
                except Exception as e:
                    logging.debug(f"Error with selector {selector}: {e}")
                    continue
            
            # Fallback: combine multiple paragraphs
            try:
                paragraphs = driver.find_elements(By.CSS_SELECTOR, 'div[slot="text-body"] p')
                if paragraphs:
                    combined_text = []
                    for p in paragraphs:
                        text = p.get_attribute("innerText")
                        if text and text.strip():
                            combined_text.append(text.strip())
                    
                    if combined_text:
                        result = '\n\n'.join(combined_text)
                        if len(result) > 50:  # Must be substantial content
                            logging.info(f"Found content using paragraph combination for post {post_id}")
                            return result
            except Exception as e:
                logging.debug(f"Error in paragraph fallback: {e}")
            
            # Final fallback: look for any substantial paragraphs
            try:
                all_paragraphs = driver.find_elements(By.CSS_SELECTOR, 'p')
                substantial_paragraphs = []
                for p in all_paragraphs:
                    text = p.get_attribute("innerText")
                    if text and text.strip() and len(text.strip()) > 30:
                        substantial_paragraphs.append(text.strip())
                
                if len(substantial_paragraphs) >= 2:  # Must have at least 2 substantial paragraphs
                    combined_text = '\n\n'.join(substantial_paragraphs[:10])  # Take first 10 paragraphs max
                    if len(combined_text) > 100:  # Must be substantial content
                        logging.info(f"Found content using final paragraph fallback for post {post_id}")
                        return combined_text
            except Exception as e:
                logging.debug(f"Error in final fallback: {e}")
            
            logging.warning(f"No post content found for {post_id} using any selector")
            return None

        except Exception as e:
            logging.warning(f"Error scraping post content for {post_id}: {e}")
            return None

    def get_post_content_json(self, post_url: str) -> Optional[str]:
        """
        Get post content using Reddit's JSON API instead of HTML scraping.
        This method is more reliable and faster than HTML scraping.
        
        :param post_url: The URL of the Reddit post
        :return: The post content as a string, or None if not found
        """
        try:
            # Add more aggressive rate limiting to avoid being blocked
            import random
            time.sleep(random.uniform(2, 4))  # Random delay 2-4 seconds
            
            # Convert Reddit URL to JSON endpoint
            json_url = post_url.rstrip('/') + '.json'
            
            headers = {
                'User-Agent': 'RedditScraper/1.0 (Educational Purpose)',
                'Accept': 'application/json',
                'Accept-Language': 'en-US,en;q=0.9',
                'DNT': '1',
                'Connection': 'keep-alive',
                'Upgrade-Insecure-Requests': '1',
            }
            
            # Use session for better connection management
            session = requests.Session()
            session.headers.update(headers)
            
            response = session.get(json_url, timeout=15)
            
            if response.status_code == 200:
                data = response.json()
                
                # Extract post content from JSON
                post_data = data[0]['data']['children'][0]['data']
                
                # Get selftext (for text posts)
                selftext = post_data.get('selftext', '')
                
                # Some posts have HTML encoded content
                selftext_html = post_data.get('selftext_html', '')
                
                # Also get the URL and check if it's an external link
                post_url_from_data = post_data.get('url', '')
                is_self_post = post_data.get('is_self', False)
                
                # Log post details for debugging
                logging.info(f"Post type: {'self' if is_self_post else 'link'}")
                logging.info(f"Post URL: {post_url_from_data}")
                logging.info(f"Selftext length: {len(selftext) if selftext else 0}")
                
                if selftext:
                    return selftext
                elif selftext_html and BeautifulSoup:
                    # Decode HTML entities and convert to text
                    decoded_html = html.unescape(selftext_html)
                    soup = BeautifulSoup(decoded_html, 'html.parser')
                    return soup.get_text(separator='\n\n', strip=True)
                elif selftext_html:
                    # Fallback if BeautifulSoup is not available
                    decoded_html = html.unescape(selftext_html)
                    # Simple HTML tag removal
                    import re
                    clean_text = re.sub(r'<[^>]+>', '', decoded_html)
                    return clean_text.strip()
                elif not is_self_post and post_url_from_data:
                    # For link posts, return a note about the external link
                    return f"This post links to: {post_url_from_data}"
                else:
                    return None
                    
            elif response.status_code == 429:
                logging.warning(f"Rate limited by Reddit API for {post_url}")
                # Wait longer before retrying
                time.sleep(30)
                return None
            elif response.status_code == 403:
                logging.warning(f"Access forbidden by Reddit for {post_url}")
                return None
            else:
                logging.warning(f"HTTP {response.status_code} for {post_url}")
                return None
                
        except requests.exceptions.RequestException as e:
            logging.error(f"Network error fetching JSON content from {post_url}: {e}")
            return None
        except Exception as e:
            logging.error(f"Error fetching JSON content from {post_url}: {e}")
            return None

    def get_post_content_hybrid(self, post_url: str, post_id: str, driver: webdriver.Chrome = None) -> Optional[str]:
        """
        Hybrid approach: Try JSON API first, fallback to HTML scraping.
        This provides the best reliability by using the faster JSON API when possible
        and falling back to HTML scraping when needed.
        
        :param post_url: The URL of the Reddit post
        :param post_id: The ID of the post
        :param driver: Chrome WebDriver instance for HTML scraping fallback
        :return: The post content as a string, or None if not found
        """
        # Try JSON API first
        content = self.get_post_content_json(post_url)
        if content:
            logging.info(f"Got content via JSON API for {post_id}")
            return content
        
        # Fallback to HTML scraping if JSON fails
        if driver:
            logging.info(f"JSON API failed, trying HTML scraping for {post_id}")
            return self.scrape_post_content(driver, post_id)
        
        logging.warning(f"Both JSON and HTML methods failed for {post_id}")
        return None

    def get_post_type(self, post_data: dict) -> str:
        """
        Determine the type of Reddit post based on its data.
        
        :param post_data: Dictionary containing post data from Reddit's JSON API
        :return: String indicating the post type ('text', 'link', 'video', 'image', 'unknown')
        """
        if post_data.get('is_self'):
            return 'text'
        elif post_data.get('is_video'):
            return 'video'
        elif post_data.get('url'):
            url = post_data['url']
            if any(url.lower().endswith(ext) for ext in ['.jpg', '.jpeg', '.png', '.gif', '.webp']):
                return 'image'
            else:
                return 'link'
        else:
            return 'unknown'

    def get_post(
        self, post: WebElement, comment_limit: int, download_media_dir: str
    ) -> Optional[Dict[str, Dict]]:
        """
        Enhanced get_post method with hybrid content extraction.
        Uses JSON API as primary method with HTML scraping as fallback.

        :param post: A WebElement representing the post to be scraped.
        :param comment_limit: The max number of comments to scrape from a post
        :param download_media_dir: indicates to download media from a post

        :return: A dictionary containing the scraped content of the post, or None if an error occurs.
        """
        try:
            content = self.scrape_post_tag(post)
            logging.info(f"Scraping post titled: {content['post-title']}")

            content["url"] = urljoin("https://www.reddit.com", content["permalink"])
            logging.info(f"Post URL: {content['url']}")

            # Create driver for potential HTML scraping and media
            driver = None
            if download_media_dir or not content.get("url"):
                driver = self.build_web_driver(headless=True)
            
            try:
                # Use hybrid approach for content extraction
                content["post"] = self.get_post_content_hybrid(
                    content["url"], 
                    content["id"], 
                    driver
                )
                
                if content["post"] is None:
                    logging.warning(f"Failed to extract content for post {content['id']}")

                # Handle media download if requested
                if download_media_dir:
                    if not driver:
                        driver = self.build_web_driver(headless=True)
                    
                    # Navigate to the post URL for media scraping
                    driver.get(content["url"])
                    
                    # Wait for page to load
                    WebDriverWait(driver, 15).until(
                        lambda d: d.execute_script("return document.readyState") == "complete"
                    )
                    time.sleep(2)  # Additional wait for media to load
                    
                    media_scraper = MediaScraper(driver)
                    media_path = media_scraper.download_media({"tag": content}, download_media_dir)
                    content["media_path"] = media_path

                # Handle comments if requested
                if comment_limit:
                    logging.info("Comment scraping NOT IMPLEMENTED")
                    # TODO: Implement comment scraping
                    # if not driver:
                    #     driver = self.build_web_driver(headless=True)
                    #     driver.get(content["url"])
                    # comment_scraper = CommentScraper(driver)
                    # comments = comment_scraper.scrape_comments(comment_limit)
                    # content["comments"] = comments

                return {"tag": content}
                
            finally:
                # Always close the driver if it was created
                if driver:
                    self.quit_web_driver(driver)

        except Exception as e:
            logging.error(
                f"Unable to scrape post at: {post}. An error has occurred: {e}"
            )
            return None

    def extract_post_data_from_element(self, post_element: WebElement) -> Dict[str, str]:
        """
        Extracts all necessary data from a WebElement immediately to avoid stale references.
        
        :param post_element: The WebElement representing a post
        :return: Dictionary containing all post data needed for processing
        """
        try:
            # Extract the tag data immediately
            tag_data = self.scrape_post_tag(post_element)
            
            # Get the post ID
            post_id = post_element.get_attribute("id")
            
            # Return all the data we need
            return {
                "id": post_id,
                "tag": tag_data,
                "permalink": tag_data.get("permalink", ""),
            }
        except Exception as e:
            logging.error(f"Error extracting data from post element: {e}")
            return None

    def process_post_data(self, post_data: Dict[str, str], comment_limit: int, download_media_dir: str) -> Dict:
        """
        Process post data using the hybrid approach without WebElement dependencies.
        
        :param post_data: Dictionary containing post data extracted from WebElement
        :param comment_limit: Maximum number of comments to scrape
        :param download_media_dir: Directory to download media files
        :return: Processed post data dictionary
        """
        if not post_data:
            return None
            
        try:
            # Extract the post URL and ID from the tag data
            tag_data = post_data["tag"]
            post_permalink = tag_data.get("permalink", "")
            post_id = post_data["id"]
            
            # Construct the full URL from permalink
            if post_permalink:
                post_url = f"https://www.reddit.com{post_permalink}"
            else:
                logging.warning(f"No permalink found for post {post_id}")
                return None
            
            # Use the hybrid approach to get enhanced content
            content_text = self.get_post_content_hybrid(post_url, post_id)
            
            # Create the content structure
            content = tag_data.copy()  # Start with tag data
            content["url"] = post_url
            content["content"] = content_text
            
            # Normalize field names for easier access
            content["title"] = content.get("post-title", "")
            content["type"] = content.get("post-type", "")
            
            if not content:
                logging.warning(f"No content found for post {post_id}")
                return None

            # Handle media download if directory is specified
            if download_media_dir:
                media_path = self.download_post_media(content, download_media_dir)
                if media_path:
                    content["media_path"] = media_path

            # Handle comments if requested
            if comment_limit:
                logging.info("Comment scraping NOT IMPLEMENTED")
                # TODO: Implement comment scraping would need separate browser instance

            return {"tag": content}
            
        except Exception as e:
            logging.error(f"Error processing post {post_data.get('id', 'unknown')}: {e}")
            return None

    def download_post_media(self, content: Dict, download_dir: str) -> Optional[str]:
        """
        Download media for a post without requiring a WebDriver for simple images.
        Only creates a MediaScraper (with driver) for complex galleries.
        
        :param content: Post content dictionary
        :param download_dir: Directory to download media
        :return: Path to downloaded media file or None
        """
        try:
            content_href = content.get("content-href", "")
            post_id = content.get("id", "")
            
            if not content_href or not post_id:
                return None
            
            # Check if it's a simple direct image URL
            media_pattern = re.compile(r"^https?://.*\.(png|jpg|jpeg|gif|bmp|webp)(\?.*)?$", re.IGNORECASE)
            gallery_pattern = re.compile(r"^https?://(www\.)?reddit\.com/gallery/[A-Za-z0-9_]+$", re.IGNORECASE)
            
            if media_pattern.match(content_href):
                # Direct image - download without WebDriver
                return self.download_direct_media(content_href, post_id, download_dir)
            elif gallery_pattern.match(content_href):
                # Gallery - requires WebDriver
                logging.info(f"Gallery post detected for {post_id}, would need WebDriver for full support")
                # For now, skip galleries to avoid driver complications
                return None
            else:
                # Not a media post
                return None
                
        except Exception as e:
            logging.error(f"Error downloading media for post: {e}")
            return None

    def download_direct_media(self, media_url: str, post_id: str, download_dir: str) -> Optional[str]:
        """
        Download a direct media file without WebDriver.
        
        :param media_url: Direct URL to the media file
        :param post_id: Post ID for naming
        :param download_dir: Directory to download to
        :return: Path to downloaded file or None
        """
        try:
            # Create download directory if it doesn't exist
            os.makedirs(download_dir, exist_ok=True)
            
            # Get file extension from URL
            import mimetypes
            
            parsed_url = urlparse(media_url)
            filename = os.path.basename(parsed_url.path)
            
            # If no filename in URL, generate one
            if not filename or '.' not in filename:
                # Try to get extension from Content-Type
                try:
                    response = requests.head(media_url, timeout=10)
                    content_type = response.headers.get('content-type', '')
                    extension = mimetypes.guess_extension(content_type) or '.jpg'
                    filename = f"{post_id}{extension}"
                except:
                    filename = f"{post_id}.jpg"
            
            # Ensure unique filename
            file_path = os.path.join(download_dir, filename)
            counter = 1
            base_name, ext = os.path.splitext(filename)
            while os.path.exists(file_path):
                filename = f"{base_name}_{counter}{ext}"
                file_path = os.path.join(download_dir, filename)
                counter += 1
            
            # Download the file
            response = requests.get(media_url, timeout=30, stream=True)
            response.raise_for_status()
            
            with open(file_path, 'wb') as f:
                for chunk in response.iter_content(chunk_size=8192):
                    f.write(chunk)
            
            logging.info(f"Downloaded media: {filename}")
            return file_path
            
        except Exception as e:
            logging.error(f"Error downloading direct media from {media_url}: {e}")
            return None

    def get_posts(
        self,
        limit: Optional[int] = 5,
        comment_limit: int = 0,
        download_media_dir: str = "",
    ) -> List[Dict]:
        """
        Retrieves and scrapes a specified number of posts from a Reddit page. Handles scrolling logic

        :param limit: The maximum number of posts to scrape. If None, no limit is applied.
        :param comment_limit: The maximum number of comments to scrape per post. If None, no limit is applied.

        :return: A list of dictionaries, each containing data about a scraped post.
        """
        if not self.validate_limit(limit):
            return []

        if not self.validate_limit(comment_limit):
            return []

        post_ids = set()
        scraped_posts = []

        with futures.ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            try:
                while True:
                    post_elements = WebDriverWait(self.driver, 10).until(
                        EC.presence_of_all_elements_located(
                            (By.TAG_NAME, "shreddit-post")
                        )
                    )

                    # Extract data from WebElements immediately to avoid stale references
                    posts_data_to_process = []

                    # Start at len(scraped_posts) to stop iteration over previously seen posts
                    for post_element in post_elements[len(scraped_posts) :]:
                        try:
                            post_id = post_element.get_attribute("id")
                            
                            if post_id not in post_ids and (limit is None or len(post_ids) < limit):
                                # Extract all data from the WebElement immediately
                                post_data = self.extract_post_data_from_element(post_element)
                                if post_data:
                                    post_ids.add(post_id)
                                    posts_data_to_process.append(post_data)
                                    
                        except Exception as e:
                            logging.warning(f"Error processing post element: {e}")
                            continue

                    # Now process the extracted data with threads (no WebElement dependencies)
                    if posts_data_to_process:
                        future_to_post = {
                            executor.submit(
                                self.process_post_data, 
                                post_data, 
                                comment_limit, 
                                download_media_dir
                            ): post_data for post_data in posts_data_to_process
                        }
                        
                        for future in futures.as_completed(future_to_post):
                            try:
                                result = future.result()
                                if result:
                                    scraped_posts.append(result)
                            except Exception as e:
                                post_data = future_to_post[future]
                                logging.error(f"Error processing post {post_data['id']}: {e}")

                    if limit is not None and len(post_ids) >= limit:
                        break

                    # Exit loop if page is unable to scroll down more
                    if not scroll_page(self.driver):
                        break

            except NoSuchElementException as e:
                logging.error(f"Error while locating elements on the page: {e}")
            except Exception as e:
                logging.error(f"An unexpected error occurred: {e}")

        # Logging
        if limit is None:
            logging.info(f"Total posts scraped: {len(post_ids)}")
        elif len(post_ids) < limit:
            logging.warning(
                f"Could not find the desired number of posts. {len(post_ids)}/{limit} posts scraped."
            )

        return scraped_posts
