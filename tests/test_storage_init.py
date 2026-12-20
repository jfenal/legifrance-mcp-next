class TestStorageInit:
    """Test storage module __init__.py."""

    def test_storage_service_import(self):
        """StorageService is importable from the storage module and is a class
        (not a function or an instance)."""
        from legifrance_mcp.src.storage.storage_service import StorageService

        assert isinstance(StorageService, type)
        assert StorageService.__name__ == "StorageService"

    def test_storage_service_instantiation(self):
        """Test that StorageService can be instantiated."""
        from legifrance_mcp.src.storage.storage_service import StorageService

        # Should be able to create instance with default parameters
        service = StorageService()
        assert service is not None
        assert service.host == "localhost"
        assert service.port == 5432

    def test_storage_service_instantiation_custom_params(self):
        """Test StorageService instantiation with custom parameters."""
        from legifrance_mcp.src.storage.storage_service import StorageService

        service = StorageService(host="custom_host", port=5433, database="custom_db")
        assert service.host == "custom_host"
        assert service.port == 5433
        assert service.database == "custom_db"
